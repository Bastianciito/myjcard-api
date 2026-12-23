import io
import json
import logging

import pytest
import structlog
from app.infra.observability.exceptions import exception_message
from app.infra.observability.logging import LogConfig, configure_logging
from app.infra.observability.redaction import scrub

ROW = 'Failing row contains (DetailRow1, line one\n[SQL: x]\nDetailRow2 "quoted", -1).'


class DatabaseError(Exception):
    def __init__(self, message: str, detail: str) -> None:
        super().__init__(message)
        self.detail = detail

    def __str__(self) -> str:
        return f"{self.args[0]}\nDETAIL:  {self.detail}"


def violation() -> DatabaseError:
    return DatabaseError('new row violates check constraint "ck_x"', ROW)


def wrapped_violation() -> RuntimeError:
    try:
        try:
            raise violation()
        except DatabaseError as error:
            raise ValueError(f"adapter: {error}\n[SQL: INSERT]") from error
    except ValueError:
        try:
            raise RuntimeError("while handling")
        except RuntimeError as outer:
            return outer


@pytest.fixture
def stream() -> io.StringIO:
    stream = io.StringIO()
    configure_logging(
        LogConfig(service="myjcard-api", version="1.4.2", env="prod", level="info"), stream=stream
    )
    return stream


def test_ac8_logged_traceback_drops_postgres_details_and_keeps_the_rest(
    stream: io.StringIO,
) -> None:
    structlog.get_logger().error("db.failed", exc_info=wrapped_violation())

    text = json.loads(stream.getvalue())["extra"]["exception"]
    assert "DetailRow" not in text
    assert text.count("DETAIL:  [REDACTED]") == 2
    assert 'violates check constraint "ck_x"' in text
    assert "[SQL: INSERT]" in text
    assert text.endswith("RuntimeError: while handling")


def test_ac8_logged_exception_group_drops_postgres_details(stream: io.StringIO) -> None:
    group = ExceptionGroup("tasks", [violation(), ValueError("other")])

    logging.getLogger("uvicorn.error").error("task failed", exc_info=group)

    text = stream.getvalue()
    assert "violates check constraint" in text
    assert "DetailRow" not in text


def test_ac8_exception_bound_as_a_value_drops_postgres_details(stream: io.StringIO) -> None:
    structlog.get_logger().error("db.failed", error=violation())
    logging.getLogger("uvicorn.error").error("failed: %s", violation())
    structlog.get_logger().error("db.failed", errors=[repr(str(violation()))])

    assert "violates check constraint" in stream.getvalue()
    assert "DetailRow" not in stream.getvalue()


def test_ac8_detail_in_plain_text_is_masked_to_the_end_of_the_text() -> None:
    assert scrub(f"failed\nDETAIL:  {ROW}\nafter") == "failed\nDETAIL:  [REDACTED]"


def test_ac8_exception_without_details_is_rendered_as_is() -> None:
    assert exception_message(ValueError("boom")) == "ValueError: boom"


def test_ac8_exception_with_a_detail_that_is_not_text_is_still_logged(stream: io.StringIO) -> None:
    error = RuntimeError("wrapped")
    error.__dict__["detail"] = ["not", "text"]

    structlog.get_logger().error("db.failed", exc_info=error)

    assert "RuntimeError: wrapped" in json.loads(stream.getvalue())["extra"]["exception"]
