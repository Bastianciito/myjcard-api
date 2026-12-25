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
from sqlalchemy.exc import DBAPIError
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
        if kind == "argument":
            await connection.execute(text("SELECT CAST(:count AS integer)"), {"count": CARD_TEXT})
        await connection.execute(text(CREATE))
        await connection.execute(text(INSERT), {"front": CARD_TEXT, "ease": 1})
        repeated = kind == "unique"
        front = CARD_TEXT if repeated else f"{CARD_TEXT} other"
        await connection.execute(text(INSERT), {"front": front, "ease": 1 if repeated else -1})


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("unique", ("IntegrityError", "23505", "uq_card_front")),
        ("check", ("IntegrityError", "23514", "ck_card_ease")),
        ("argument", ("DataError", "22000", None)),
    ],
)
async def test_ac_wp008_a_database_error_leaves_only_class_sqlstate_and_constraint(
    kind: str,
    expected: tuple[str, str, str | None],
    owner_settings: Settings,
    log_stream: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error_class, sqlstate, constraint = expected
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
    raised: list[DBAPIError] = []

    @app.get("/violate")
    async def violate_constraint() -> None:
        tracer = app.state.telemetry.tracer_provider.get_tracer("test")
        with tracer.start_as_current_span("ingest.batch"):
            try:
                await violate(app.state.engine, kind)
            except DBAPIError as error:
                raised.append(error)
                raise

    async with serve(app) as http:
        response = await http.get("/violate")

    assert response.status_code == 500
    assert "RowLeak" not in response.text
    assert raised[0].orig is not None
    assert "RowLeak1" in str(raised[0].orig.__cause__)

    [line] = [line for line in log_lines(log_stream) if line["event"] == "http.unhandled_exception"]
    logged = line["extra"]["exception"]
    details = f"SQLSTATE {sqlstate}" + (f", constraint {constraint}" if constraint else "")
    assert logged.endswith(f"sqlalchemy.exc.{error_class}: [REDACTED] {details}")
    assert "in violate_constraint" in logged

    spans = exporter.get_finished_spans()
    recorded = log_stream.getvalue() + "".join(span.to_json() for span in spans)
    for driver_text in ("RowLeak", "violates", "invalid input", "[SQL:"):
        assert driver_text not in recorded

    [domain_span] = [span for span in spans if span.name == "ingest.batch"]
    attributes = domain_span.attributes or {}
    assert attributes["error.type"] == error_class
    assert attributes.get("db.response.status_code") == sqlstate
    assert attributes.get("myjcard.db.constraint") == constraint
    [event] = domain_span.events
    assert (event.attributes or {})["exception.type"] == f"sqlalchemy.exc.{error_class}"
    failed = [span for span in spans if span.status.status_code is StatusCode.ERROR]
    assert len(failed) >= 3
    assert {span.status.description for span in failed} <= {"[REDACTED]", None}
