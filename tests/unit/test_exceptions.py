import io
import json
import logging

import asyncpg
import pytest
import structlog
from app.infra.observability.exceptions import exception_message
from app.infra.observability.logging import LogConfig, configure_logging
from app.infra.observability.redaction import scrub
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import DBAPIError, PendingRollbackError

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


DRIVER_TEXTS = [f"DriverText{number}" for number in range(4)]


def wrong_argument() -> DBAPIError:
    try:
        try:
            raise ValueError(DRIVER_TEXTS[0])
        except ValueError as cause:
            raise asyncpg.DataError(DRIVER_TEXTS[1]) from cause
    except asyncpg.DataError as driver:
        error = DBAPIError(DRIVER_TEXTS[2], None, driver)
        error.__cause__ = driver
        error.add_note(DRIVER_TEXTS[3])
        return error


def test_ac_wp008_no_link_of_a_database_error_keeps_its_text(stream: io.StringIO) -> None:
    error = wrong_argument()
    outer = RuntimeError(f"adapter: {error.__cause__}")
    outer.__cause__ = error

    structlog.get_logger().error("db.failed", exc_info=outer)
    structlog.get_logger().error("db.failed", exc_info=ExceptionGroup("tasks", [outer]))
    structlog.get_logger().error("db.failed", error=outer, errors=[error])
    logging.getLogger("uvicorn.error").error("failed: %s", error)
    structlog.get_logger().error("db.failed", reason=str(PendingRollbackError(f"was: {error}")))

    assert "DriverText" not in stream.getvalue()
    text = json.loads(stream.getvalue().splitlines()[0])["extra"]["exception"]
    assert "ValueError: [REDACTED]" in text
    assert "DataError: [REDACTED]" in text
    assert text.endswith("\n\nRuntimeError: [REDACTED] SQLSTATE 22000")


def test_ac_wp008_an_error_raised_while_handling_a_database_error_is_hidden(
    stream: io.StringIO,
) -> None:
    error = RuntimeError(DRIVER_TEXTS[0])
    error.__context__ = wrong_argument()
    error.__suppress_context__ = True
    error.add_note(DRIVER_TEXTS[1])

    structlog.get_logger().error("db.failed", exc_info=error, error=error)

    assert "DriverText" not in stream.getvalue()
    assert exception_message(error) == "RuntimeError: [REDACTED] SQLSTATE 22000"


def test_ac_wp008_a_library_message_about_a_database_error_is_replaced(
    stream: io.StringIO,
) -> None:
    error = RuntimeError(DRIVER_TEXTS[0])
    error.__context__ = wrong_argument()
    logger = logging.getLogger("asyncio")
    exc_info = (type(error), error, None)
    never_retrieved = f"exception was never retrieved: {error!r}"

    logger.error("failed: %s", error)
    logger.error("failed: %(error)r", {"error": error})
    logger.error(error)
    logger.error(never_retrieved, exc_info=exc_info)
    logger.error("closed: %s", "peer", exc_info=(None, None, None))

    messages = [json.loads(line)["extra"]["message"] for line in stream.getvalue().splitlines()]
    assert "DriverText" not in stream.getvalue()
    assert messages == ["RuntimeError: [REDACTED] SQLSTATE 22000"] * 4 + ["closed: peer"]


def raise_from_a_line_with_data() -> None:
    raise asyncpg.DataError("SourceLeak1")


def test_ac_wp008_the_traceback_of_a_database_error_shows_no_source_line(
    stream: io.StringIO,
) -> None:
    try:
        raise_from_a_line_with_data()
    except asyncpg.DataError:
        structlog.get_logger().exception("db.failed")

    text = json.loads(stream.getvalue())["extra"]["exception"]
    assert "SourceLeak1" not in text
    assert text.startswith("Traceback (most recent call last):\n")
    assert "in raise_from_a_line_with_data\n" in text


def test_ac_wp008_a_validation_error_is_logged_within_its_limits() -> None:
    names = tuple(f"part{number}" for number in range(7))
    location = (*names, "x" * 64, "part8")
    errors: list[dict[str, object]] = [
        {"type": f"kind{number}", "loc": location} for number in range(21)
    ]
    errors[0] = {"type": "kind0", "loc": ("x" * 65, 3)}

    message = exception_message(RequestValidationError(errors))

    shown = f"{'.'.join(names)}.{'x' * 64}"
    listed = ", ".join(f"kind{number} at {shown}" for number in range(1, 20))
    expected = f"[REDACTED] 21 errors: kind0 at [TRUNCATED].3, {listed}"
    assert message == f"RequestValidationError: {expected}"


@pytest.mark.parametrize(
    "text",
    [
        "(builtins.ValueError) DriverText",
        "(sqlalchemy.dialects.postgresql.asyncpg.Error) <class 'asyncpg.X'>: DriverText",
        "<class 'asyncpg.exceptions.UniqueViolationError'>: DriverText\n[SQL: DriverText]",
        "asyncpg.exceptions.UniqueViolationError: DriverText",
        "fastapi.exceptions.ResponseValidationError: DriverText",
    ],
)
def test_ac_wp008_a_database_error_written_as_text_keeps_only_its_class(text: str) -> None:
    scrubbed = scrub(f"before {text}")

    assert "DriverText" not in scrubbed
    assert scrubbed.startswith(f"before {text[:12]}")


def test_ac_wp008_names_of_modules_in_text_are_not_errors() -> None:
    text = "asyncpg.connection: open, sqlalchemy.pool: ready"

    assert scrub(text) == text
