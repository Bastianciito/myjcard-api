import io
import logging
from collections.abc import AsyncIterator, Callable

import pytest
import structlog
from app.domain.templates import TemplateError, TemplateErrorCode
from app.infra.observability.logging import LogConfig, configure_logging
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.conftest import log_lines, serve
from tests.integration.test_database_errors import owner_settings, traced_app

__all__ = ["owner_settings", "traced_app"]

pytestmark = pytest.mark.anyio

CARD_TEXT = "CardSecret"


def not_a_number() -> None:
    int(CARD_TEXT)


def missing_key() -> None:
    empty: dict[str, str] = {}
    empty[CARD_TEXT]


def plain() -> None:
    raise RuntimeError(f"cannot save {CARD_TEXT}")


def chained() -> None:
    try:
        int(CARD_TEXT)
    except ValueError as error:
        raise LookupError(CARD_TEXT) from error


def grouped() -> None:
    raise ExceptionGroup(CARD_TEXT, [ValueError(CARD_TEXT)])


def noted() -> None:
    error = RuntimeError("x")
    error.add_note(CARD_TEXT)
    raise error


@pytest.mark.parametrize("fail", [not_a_number, missing_key, plain, chained, grouped, noted])
async def test_ac_wp107_the_message_of_an_ordinary_error_is_hidden(
    fail: Callable[[], None],
    traced_app: tuple[FastAPI, InMemorySpanExporter],
    log_stream: io.StringIO,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, exporter = traced_app

    @app.get("/fail")
    async def failing() -> None:
        with app.state.telemetry.tracer_provider.get_tracer("t").start_as_current_span("domain"):
            fail()

    async with serve(app) as http:
        response = await http.get("/fail")

    assert response.status_code == 500
    [line] = [item for item in log_lines(log_stream) if item["event"] == "http.unhandled_exception"]
    assert f"in {fail.__name__}\n" in line["extra"]["exception"]
    assert "[REDACTED]" in line["extra"]["exception"]
    printed = capsys.readouterr()
    recorded = "".join(
        [response.text, log_stream.getvalue(), printed.out, printed.err]
        + [span.to_json() for span in exporter.get_finished_spans()]
    )
    assert CARD_TEXT not in recorded


async def test_ac_wp107_the_message_of_an_error_of_our_own_classes_is_shown(
    traced_app: tuple[FastAPI, InMemorySpanExporter], log_stream: io.StringIO
) -> None:
    app, _ = traced_app

    @app.get("/fail")
    async def failing() -> None:
        raise TemplateError(TemplateErrorCode.UNKNOWN_FIELD, 7)

    async with serve(app) as http:
        await http.get("/fail")

    [line] = [item for item in log_lines(log_stream) if item["event"] == "http.unhandled_exception"]
    assert "template_unknown_field at position 7" in line["extra"]["exception"]


async def test_ac_wp107_an_error_after_the_answer_started_keeps_its_text_hidden(
    traced_app: tuple[FastAPI, InMemorySpanExporter], log_stream: io.StringIO
) -> None:
    app, exporter = traced_app

    async def body() -> AsyncIterator[bytes]:
        yield b"start"
        plain()

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(body())

    async with serve(app) as http:
        with pytest.raises(RuntimeError) as raised:
            await http.get("/stream")
        logging.getLogger("uvicorn.error").error(
            "Exception in ASGI application", exc_info=raised.value
        )

    recorded = log_stream.getvalue() + "".join(
        span.to_json() for span in exporter.get_finished_spans()
    )
    assert "uvicorn.error.log" in recorded
    assert CARD_TEXT not in recorded


def test_ac_wp107_outside_a_request_the_message_stays(log_stream: io.StringIO) -> None:
    configure_logging(
        LogConfig(service="myjcard-api", version="1", env="prod", level="info"), stream=log_stream
    )

    structlog.get_logger().error("job.failed", exc_info=RuntimeError("disk is full"))

    assert "disk is full" in log_stream.getvalue()
