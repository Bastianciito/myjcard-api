import logging
import re
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import IO, Any

import structlog
from opentelemetry import trace
from structlog.typing import EventDict, Processor, WrappedLogger

REDACTED = "[REDACTED]"
SENSITIVE_KEY_PARTS = (
    "authorization",
    "cookie",
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "secret",
    "token",
    "api_key",
    "apikey",
    "session",
    "credential",
    "private_key",
    "input_value",
)
NOTE_CONTENT_KEYS = frozenset({"fields", "note_fields"})
TOP_LEVEL_KEYS = ("trace_id", "span_id", "request_id", "principal", "http")
MAX_SCRUB_CHARS = 32_768
MAX_QUOTED_VALUE_CHARS = 1024
TRUNCATED = "[TRUNCATED]"
HEADER_LINE = re.compile(
    r"(?i)(?<![\w-])((?:proxy-)?authorization|(?:set-)?cookie)(\s*+[:=]\s*+)[^\r\n]*+"
)
VALIDATION_INPUT = re.compile(r"(input_value=)(?:[^,\n]++|,(?! input_type=))*+")
URL_CREDENTIALS = re.compile(r"(://[^\s/?#@:]*+:)[^\s/?#]*@")
PERSONAL_ACCESS_TOKEN = re.compile(r"mjc_pat_[A-Za-z0-9_\-]++")
AUTH_SCHEME = re.compile(r"(?<![\w-])((?i:bearer)|Basic|Digest)\s++[^\s\"',;\\]++")
ASSIGNMENT = re.compile(
    r"(?<![\w-])([\"']?+)([A-Za-z_][\w-]*+)\1(\s*+[:=]\s*+)"
    rf"(\"(?:[^\"\\\n]|\\.){{0,{MAX_QUOTED_VALUE_CHARS}}}+\""
    rf"|'(?:[^'\\\n]|\\.){{0,{MAX_QUOTED_VALUE_CHARS}}}+'"
    r"|[\"'][^\s\"'\\]++"
    r"|[^\s&;,'\"{}\[\]()]++)"
)
JSON_SCALARS = (bool, int, float, type(None))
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


def _is_sensitive(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return normalized in NOTE_CONTENT_KEYS or any(
        part in normalized for part in SENSITIVE_KEY_PARTS
    )


def _masked_value(value: str) -> str:
    opening = value[0]
    if opening not in "\"'":
        return REDACTED
    closed = len(value) > 1 and value.endswith(opening)
    return f"{opening}{REDACTED}{opening if closed else ''}"


def _mask_assignment(match: re.Match[str]) -> str:
    quote, name, separator, value = match.groups()
    if not _is_sensitive(name):
        return match.group(0)
    return f"{quote}{name}{quote}{separator}{_masked_value(value)}"


def mask_secrets(value: str) -> str:
    value = HEADER_LINE.sub(rf"\g<1>\g<2>{REDACTED}", value)
    value = VALIDATION_INPUT.sub(rf"\g<1>{REDACTED}", value)
    value = URL_CREDENTIALS.sub(rf"\g<1>{REDACTED}@", value)
    value = PERSONAL_ACCESS_TOKEN.sub(REDACTED, value)
    value = AUTH_SCHEME.sub(rf"\g<1> {REDACTED}", value)
    return ASSIGNMENT.sub(_mask_assignment, value)


def _truncated(value: str) -> str:
    if len(value) <= MAX_SCRUB_CHARS:
        return value
    head = value[:MAX_SCRUB_CHARS]
    cut = max(head.rfind(separator) for separator in (" ", "\n", "\t", "\r"))
    return head[: cut + 1] + TRUNCATED


def scrub(value: str) -> str:
    return mask_secrets(_truncated(value))


def _text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, BaseException):
        return f"{type(value).__name__}: {value}"
    return repr(value)


def redact(value: Any) -> Any:
    if isinstance(value, JSON_SCALARS):
        return value
    if isinstance(value, Mapping):
        return {
            scrub(_text(key)): redact(item)
            for key, item in value.items()
            if not _is_sensitive(_text(key))
        }
    if isinstance(value, list | tuple):
        return [redact(item) for item in value]
    if isinstance(value, set | frozenset):
        return sorted(scrub(_text(item)) for item in value)
    return scrub(_text(value))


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
        structlog.stdlib.add_log_level,
        _add_timestamp,
        _add_trace_context,
    ]


def _formatter(config: LogConfig) -> structlog.stdlib.ProcessorFormatter:
    return structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[_name_foreign_event, *_shared_processors()],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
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
def bind_request(request_id: str, principal: str | None = None) -> Iterator[None]:
    values = {"request_id": request_id}
    if principal is not None:
        values["principal"] = principal
    with structlog.contextvars.bound_contextvars(**values):
        yield
