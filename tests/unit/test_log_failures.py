import io
import json
import logging
from collections.abc import Callable
from typing import Any

import pytest
import structlog
from app.infra.observability.logging import LogConfig, bind_request, configure_logging
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from opentelemetry.sdk.trace import TracerProvider
from sqlalchemy.exc import DBAPIError, IntegrityError
from structlog.stdlib import ProcessorFormatter

SECRET = "FailureLeak1"


@pytest.fixture
def stream(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    stream = io.StringIO()
    configure_logging(
        LogConfig(service="myjcard-api", version="1.4.2", env="prod", level="info"), stream=stream
    )
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    return stream


class UnprintableError(Exception):
    def __str__(self) -> str:
        raise ValueError(SECRET)


def database_error(context: BaseException) -> IntegrityError:
    error = IntegrityError("INSERT", {"front": SECRET}, Exception(SECRET))
    error.__context__ = context
    return error


def caused(message: str, cause: BaseException) -> RuntimeError:
    error = RuntimeError(message)
    error.__cause__ = cause
    return error


ERRORS: dict[str, Callable[[], Exception]] = {
    "dict_argument": lambda: database_error(HTTPException(409, {"code": SECRET})),
    "list_argument": lambda: database_error(ValueError([SECRET, {"nested": [SECRET]}])),
    "group": lambda: ExceptionGroup("tasks", [database_error(ValueError([SECRET]))]),
    "validation": lambda: RequestValidationError(
        [{"type": "missing", "loc": ("body", "x"), "input": {"password": SECRET}}]
    ),
    "unprintable": UnprintableError,
    "unprintable_below": lambda: database_error(UnprintableError()),
    "quoted_params": lambda: caused(
        f"failed with {{'front': '{SECRET}'}}", DBAPIError("INSERT", {"front": SECRET}, Exception())
    ),
    "quoted_param_value": lambda: caused(
        f"failed on {SECRET}", DBAPIError("INSERT", [{"front": SECRET}], Exception())
    ),
}


@pytest.mark.parametrize("name", list(ERRORS))
def test_ac_wp008_no_error_loses_its_record_or_reaches_stderr(
    name: str, stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    error = ERRORS[name]()

    structlog.get_logger().error("db.failed", exc_info=error, note=f"password={SECRET}")
    structlog.get_logger().error("db.failed", error=error)
    logging.getLogger("uvicorn.error").error("failed", exc_info=error)

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [line["event"] for line in lines] == ["db.failed", "db.failed", "uvicorn.error.log"]
    assert type(error).__name__ in lines[0]["extra"]["exception"]
    assert SECRET not in stream.getvalue()
    assert capsys.readouterr().err == ""


def failing(*_: Any) -> Any:
    raise RuntimeError(SECRET)


def formatter() -> ProcessorFormatter:
    [found] = [
        handler.formatter
        for handler in logging.getLogger().handlers
        if isinstance(handler.formatter, ProcessorFormatter)
    ]
    return found


def log_with_a_secret() -> None:
    try:
        raise KeyError(SECRET) from database_error(ValueError())
    except KeyError:
        structlog.get_logger().exception("db.failed", password=SECRET)
        logging.getLogger("uvicorn.error").exception("failed %s", SECRET)


@pytest.mark.parametrize("position", range(5))
def test_ac_wp008_a_processor_that_fails_leaves_only_class_names(
    position: int, stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    processors = list(formatter().processors)
    processors[position] = failing
    formatter().processors = processors

    with bind_request("req-1"):
        log_with_a_secret()

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    chained = ["KeyError", "IntegrityError", "ValueError"]
    raised_at = f"{__file__}:{log_with_a_secret.__code__.co_firstlineno + 2}"
    failed_at = f"{__file__}:{failing.__code__.co_firstlineno + 1}"
    assert [line["event"] for line in lines] == ["logging.render_failed"] * 2
    assert lines[0].pop("ts")
    assert lines[0] == {
        "level": "error",
        "service": "myjcard-api",
        "version": "1.4.2",
        "env": "prod",
        "event": "logging.render_failed",
        "request_id": "req-1",
        "extra": {
            "error": {"classes": chained, "at": raised_at},
            "failure": {"classes": ["RuntimeError", *chained], "at": failed_at},
        },
    }
    assert lines[1]["extra"] == lines[0]["extra"]
    assert SECRET not in stream.getvalue()
    assert capsys.readouterr().err == ""


def test_ac_wp008_a_line_that_cannot_be_rendered_keeps_its_trace_id(stream: io.StringIO) -> None:
    formatter().processors = [failing]

    with TracerProvider().get_tracer("test").start_as_current_span("ingest.batch") as span:
        structlog.get_logger().error("db.failed")

    line = json.loads(stream.getvalue())
    assert line["trace_id"] == format(span.get_span_context().trace_id, "032x")


def test_ac_wp008_a_library_message_that_cannot_be_built_leaves_only_class_names(
    stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    root = logging.getLogger()
    root.handlers = [handler for handler in root.handlers if handler.formatter is formatter()]

    logging.getLogger("uvicorn.error").error("count %d", SECRET)

    [line] = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert line["extra"]["error"] is None
    assert line["extra"]["failure"]["classes"] == ["TypeError"]
    assert capsys.readouterr().err == ""


def test_ac_wp008_a_stream_that_cannot_be_written_never_prints_the_event(
    stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    stream.close()

    log_with_a_secret()

    assert logging.raiseExceptions
    assert capsys.readouterr().err == "a log line could not be written: ValueError\n" * 2
