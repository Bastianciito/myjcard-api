import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import IO

import structlog
from opentelemetry import trace
from structlog.typing import EventDict, Processor, WrappedLogger

from app.domain.principal import Principal
from app.infra.observability.exceptions import render_exception
from app.infra.observability.redaction import redact

TOP_LEVEL_KEYS = ("trace_id", "span_id", "request_id", "principal", "http")
SILENCED_LOGGERS = {
    "sqlalchemy": logging.WARNING,
    "httpx": logging.WARNING,
    "httpcore": logging.WARNING,
    "uvicorn.access": logging.CRITICAL + 1,
}
BRIDGED_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "sqlalchemy", "alembic")


@dataclass(frozen=True)
class LogConfig:
    service: str
    version: str
    env: str
    level: str


@dataclass
class RequestLog:
    request_id: str
    principal: Principal | None = None


_current_request: ContextVar[RequestLog | None] = ContextVar("current_request", default=None)


def _add_request(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    request = _current_request.get()
    if request is not None:
        event_dict["request_id"] = request.request_id
        if request.principal is not None:
            event_dict["principal"] = request.principal
    return event_dict


def _add_timestamp(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    moment = datetime.now(UTC).isoformat(timespec="milliseconds")
    event_dict["ts"] = moment.replace("+00:00", "Z")
    return event_dict


def _add_trace_context(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        event_dict["trace_id"] = format(context.trace_id, "032x")
        event_dict["span_id"] = format(context.span_id, "016x")
    return event_dict


def _name_foreign_event(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    record = event_dict.get("_record")
    if isinstance(record, logging.LogRecord):
        event_dict["logger"] = record.name
        event_dict["message"] = event_dict["event"]
        event_dict["event"] = f"{record.name}.log"
    return event_dict


def _redact_event(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    redacted: EventDict = redact(event_dict)
    principal = event_dict.get("principal")
    if type(principal) is Principal:
        redacted["principal"] = str(principal)
    return redacted


def _shaper(config: LogConfig) -> Processor:
    def shape(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
        shaped: EventDict = {
            "ts": event_dict.pop("ts"),
            "level": event_dict.pop("level"),
            "service": config.service,
            "version": config.version,
            "env": config.env,
            "event": event_dict.pop("event"),
        }
        for key in TOP_LEVEL_KEYS:
            if key in event_dict:
                shaped[key] = event_dict.pop(key)
        if event_dict:
            shaped["extra"] = event_dict
        return shaped

    return shape


def _shared_processors() -> list[Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        _add_request,
        structlog.stdlib.add_log_level,
        _add_timestamp,
        _add_trace_context,
    ]


def _formatter(config: LogConfig) -> structlog.stdlib.ProcessorFormatter:
    return structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[_name_foreign_event, *_shared_processors()],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.ExceptionRenderer(render_exception),
            _redact_event,
            _shaper(config),
            structlog.processors.JSONRenderer(),
        ],
    )


def configure_logging(config: LogConfig, stream: IO[str] | None = None) -> None:
    handler = logging.StreamHandler(stream if stream is not None else sys.stdout)
    handler.setFormatter(_formatter(config))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(config.level.upper())
    for name in BRIDGED_LOGGERS:
        bridged = logging.getLogger(name)
        bridged.handlers = []
        bridged.propagate = True
    for name, level in SILENCED_LOGGERS.items():
        logging.getLogger(name).setLevel(level)
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *_shared_processors(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )


@contextmanager
def bind_request(request_id: str, principal: Principal | None = None) -> Iterator[RequestLog]:
    request = RequestLog(request_id, principal)
    token = _current_request.set(request)
    try:
        yield request
    finally:
        _current_request.reset(token)
