import json
import logging
import sys
import threading
import traceback
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import islice
from types import TracebackType
from typing import IO, override

import structlog
from opentelemetry import trace
from structlog.typing import EventDict, Processor, WrappedLogger

from app.domain.principal import Principal
from app.infra.observability.exceptions import exception_message, render_exception
from app.infra.observability.quoted_data import (
    MAX_REPORTED_ERRORS,
    chain,
    hide_messages_of,
    ordinary_messages_hidden,
    quotes_data,
)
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


def _timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _add_timestamp(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    event_dict["ts"] = _timestamp()
    return event_dict


def _trace_context() -> dict[str, str]:
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return {}
    return {
        "trace_id": format(context.trace_id, "032x"),
        "span_id": format(context.span_id, "016x"),
    }


def _add_trace_context(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    event_dict.update(_trace_context())
    return event_dict


def _foreign_message(
    record: logging.LogRecord, arguments: Iterable[object] | None, message: str
) -> str:
    values = arguments.values() if isinstance(arguments, Mapping) else arguments
    candidates = [record.msg, *(record.exc_info or ()), *(values or ())]
    errors = {id(item): item for item in candidates if isinstance(item, BaseException)}
    hidden = [exception_message(error) for error in errors.values() if quotes_data(error)]
    return ", ".join(hidden) or message


def _name_foreign_event(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    record = event_dict.get("_record")
    if isinstance(record, logging.LogRecord):
        event_dict["logger"] = record.name
        event_dict["message"] = _foreign_message(
            record, event_dict.pop("positional_args"), event_dict["event"]
        )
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


def _logged_error(record: logging.LogRecord, active: BaseException | None) -> BaseException | None:
    exc_info = record.msg.get("exc_info") if isinstance(record.msg, dict) else record.exc_info
    if isinstance(exc_info, tuple):
        exc_info = exc_info[1]
    if isinstance(exc_info, BaseException):
        return exc_info
    return active if exc_info else None


def _classes_and_place(error: BaseException) -> dict[str, object]:
    frames = list(traceback.walk_tb(error.__traceback__))
    return {
        "classes": [type(link).__name__ for link in islice(chain(error), MAX_REPORTED_ERRORS)],
        "at": f"{frames[-1][0].f_code.co_filename}:{frames[-1][1]}" if frames else None,
    }


class SafeFormatter(structlog.stdlib.ProcessorFormatter):
    config: LogConfig

    @override
    def format(self, record: logging.LogRecord) -> str:
        active = sys.exception()
        try:
            return super().format(record)
        except Exception as failure:  # noqa: BLE001
            return self._class_names(record, _logged_error(record, active), failure)

    def _class_names(
        self, record: logging.LogRecord, error: BaseException | None, failure: Exception
    ) -> str:
        request = _current_request.get()
        line: dict[str, object] = {
            "ts": _timestamp(),
            "level": record.levelname.lower(),
            "service": self.config.service,
            "version": self.config.version,
            "env": self.config.env,
            "event": "logging.render_failed",
            **_trace_context(),
        }
        if request is not None:
            line["request_id"] = request.request_id
        line["extra"] = {
            "error": None if error is None else _classes_and_place(error),
            "failure": _classes_and_place(failure),
        }
        return json.dumps(line)


class SafeStreamHandler(logging.StreamHandler[IO[str]]):
    @override
    def handleError(self, record: logging.LogRecord) -> None:
        failure = type(sys.exception()).__name__
        with suppress(Exception):
            sys.stderr.write(f"a log line could not be written: {failure}\n")


def _formatter(config: LogConfig) -> structlog.stdlib.ProcessorFormatter:
    formatter = SafeFormatter(
        pass_foreign_args=True,
        foreign_pre_chain=[_name_foreign_event, *_shared_processors()],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.ExceptionRenderer(render_exception),
            _redact_event,
            _shaper(config),
            structlog.processors.JSONRenderer(),
        ],
    )
    formatter.config = config
    return formatter


def _log_uncaught(
    _: type[BaseException], error: BaseException | None, __: TracebackType | None
) -> None:
    if error is not None and not isinstance(error, SystemExit):
        structlog.get_logger().critical("process.uncaught_error", exc_info=error)


def _log_uncaught_in_thread(failure: threading.ExceptHookArgs) -> None:
    _log_uncaught(failure.exc_type, failure.exc_value, failure.exc_traceback)


def log_what_python_prints() -> None:
    logging.captureWarnings(capture=True)
    sys.excepthook = _log_uncaught
    threading.excepthook = _log_uncaught_in_thread


def configure_logging(config: LogConfig, stream: IO[str] | None = None) -> None:
    handler = SafeStreamHandler(stream if stream is not None else sys.stdout)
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
    log_what_python_prints()


@contextmanager
def bind_request(request_id: str, principal: Principal | None = None) -> Iterator[RequestLog]:
    request = RequestLog(request_id, principal)
    token = _current_request.set(request)
    hidden = ordinary_messages_hidden.set(True)
    try:
        yield request
    except BaseException as error:
        hide_messages_of(error)
        raise
    finally:
        ordinary_messages_hidden.reset(hidden)
        _current_request.reset(token)
