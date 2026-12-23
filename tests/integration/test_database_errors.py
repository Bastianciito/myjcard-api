import io

import pytest
from app import main
from app.config import Settings
from app.infra.observability.telemetry import Telemetry, configure_telemetry
from fastapi import FastAPI
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import log_lines, serve
from tests.integration.conftest import DatabaseServer

pytestmark = pytest.mark.anyio

CARD_TEXT = "RowLeak1 line one\nRowLeak2 'line' \"two\""
CREATE = """
CREATE TABLE app.card (
    front text CONSTRAINT uq_card_front UNIQUE,
    ease integer CONSTRAINT ck_card_ease CHECK (ease > 0)
)
"""
INSERT = "INSERT INTO app.card (front, ease) VALUES (:front, :ease)"


@pytest.fixture
def owner_settings(settings: Settings, database_server: DatabaseServer) -> Settings:
    url = type(settings.database_url)(database_server.url("myjcard_owner"))
    return settings.model_copy(update={"database_url": url, "otel_sdk_disabled": False})


async def violate(engine: AsyncEngine, kind: str) -> None:
    async with engine.connect() as connection:
        await connection.execute(text(CREATE))
        await connection.execute(text(INSERT), {"front": CARD_TEXT, "ease": 1})
        repeated = kind == "unique"
        front = CARD_TEXT if repeated else f"{CARD_TEXT} other"
        await connection.execute(text(INSERT), {"front": front, "ease": 1 if repeated else -1})


@pytest.mark.parametrize(
    ("kind", "constraint"), [("unique", "uq_card_front"), ("check", "ck_card_ease")]
)
async def test_ac8_constraint_violation_leaves_no_row_content_in_log_or_spans(
    kind: str,
    constraint: str,
    owner_settings: Settings,
    log_stream: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()

    def in_memory(app: FastAPI, engine: AsyncEngine, settings: Settings) -> Telemetry | None:
        return configure_telemetry(
            app,
            engine,
            settings,
            span_processor=SimpleSpanProcessor(exporter),
            metric_reader=InMemoryMetricReader(),
        )

    monkeypatch.delenv("OTEL_SDK_DISABLED")
    monkeypatch.setattr(main, "configure_telemetry", in_memory)
    app = main.create_app(owner_settings)
    raised: list[IntegrityError] = []

    @app.get("/violate")
    async def violate_constraint() -> None:
        tracer = app.state.telemetry.tracer_provider.get_tracer("test")
        with tracer.start_as_current_span("ingest.batch"):
            try:
                await violate(app.state.engine, kind)
            except IntegrityError as error:
                raised.append(error)
                raise

    async with serve(app) as http:
        response = await http.get("/violate")

    assert response.status_code == 500
    assert "RowLeak" not in response.text
    assert raised[0].orig is not None
    assert "RowLeak1" in str(raised[0].orig.__cause__)

    [line] = [line for line in log_lines(log_stream) if line["event"] == "http.unhandled_exception"]
    assert constraint in line["extra"]["exception"]
    assert "DETAIL:  [REDACTED]" in line["extra"]["exception"]
    assert "[SQL: INSERT INTO app.card" in line["extra"]["exception"]
    assert "RowLeak" not in log_stream.getvalue()

    spans = exporter.get_finished_spans()
    assert "RowLeak" not in "".join(span.to_json() for span in spans)
    failed = [span for span in spans if constraint in str(span.status.description)]
    assert len(failed) >= 2
    assert all(span.status.status_code is StatusCode.ERROR for span in failed)
    [domain_span] = [span for span in spans if span.name == "ingest.batch"]
    [event] = domain_span.events
    assert event.name == "exception"
    assert constraint in str((event.attributes or {})["exception.message"])
