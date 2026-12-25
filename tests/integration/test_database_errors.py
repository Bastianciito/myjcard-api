import io
from collections.abc import Callable

import pytest
from app import main
from app.config import Settings
from app.infra.observability.telemetry import Telemetry, configure_telemetry
from fastapi import Depends, FastAPI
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


@pytest.fixture
def traced_app(
    owner_settings: Settings, log_stream: io.StringIO, monkeypatch: pytest.MonkeyPatch
) -> tuple[FastAPI, InMemorySpanExporter]:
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
    return main.create_app(owner_settings), exporter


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
    traced_app: tuple[FastAPI, InMemorySpanExporter],
    log_stream: io.StringIO,
) -> None:
    error_class, sqlstate, constraint = expected
    app, exporter = traced_app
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
    assert "error.type" not in attributes
    assert attributes.get("db.response.status_code") == sqlstate
    assert attributes.get("myjcard.db.constraint") == constraint
    [event] = domain_span.events
    assert (event.attributes or {})["exception.type"] == f"sqlalchemy.exc.{error_class}"
    failed = [span for span in spans if span.status.status_code is StatusCode.ERROR]
    assert len(failed) >= 3
    assert {span.status.description for span in failed} <= {"[REDACTED]", None}


def quoted(error: DBAPIError) -> None:
    raise RuntimeError(f"adapter: {error!r}") from error


def quoted_driver(error: DBAPIError) -> None:
    raise RuntimeError(f"adapter: {error.orig!r}") from error


def noted(error: DBAPIError) -> None:
    outer = RuntimeError("adapter")
    outer.add_note(str(error.orig))
    raise outer from error


def noted_inside(error: DBAPIError) -> None:
    error.add_note(CARD_TEXT)
    raise RuntimeError("adapter") from error


def suppressed(error: DBAPIError) -> None:
    raise RuntimeError(f"adapter: {error.orig}") from None


def suppressed_with_the_value(_: DBAPIError) -> None:
    raise RuntimeError(CARD_TEXT) from None


def grouped(error: DBAPIError) -> None:
    raise ExceptionGroup(f"tasks: {error.orig!r}", [ValueError(CARD_TEXT), error]) from None


def nested(error: DBAPIError) -> None:
    try:
        suppressed(error)
    except RuntimeError as middle:
        try:
            raise LookupError(f"service: {middle!r}") from None
        except LookupError as outer:
            raise RuntimeError(f"route: {outer!r}") from outer


@pytest.mark.parametrize("place", ["route", "dependency"])
@pytest.mark.parametrize(
    "wrap",
    [
        quoted,
        quoted_driver,
        noted,
        noted_inside,
        suppressed,
        suppressed_with_the_value,
        grouped,
        nested,
    ],
)
async def test_ac_wp008_an_error_around_a_database_error_never_shows_its_text(
    wrap: Callable[[DBAPIError], None],
    place: str,
    traced_app: tuple[FastAPI, InMemorySpanExporter],
    log_stream: io.StringIO,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app, exporter = traced_app

    async def fail() -> None:
        tracer = app.state.telemetry.tracer_provider.get_tracer("test")
        with tracer.start_as_current_span("ingest.batch"):
            try:
                await violate(app.state.engine, "unique")
            except DBAPIError as error:
                wrap(error)

    async def succeed() -> None: ...

    dependencies = [Depends(fail)] if place == "dependency" else []
    app.get("/violate", dependencies=dependencies)(succeed if dependencies else fail)

    async with serve(app) as http:
        response = await http.get("/violate")

    [line] = [line for line in log_lines(log_stream) if line["event"] == "http.unhandled_exception"]
    logged = line["extra"]["exception"]
    spans = exporter.get_finished_spans()
    printed = capsys.readouterr()
    recorded = "".join(
        [response.text, log_stream.getvalue(), printed.out, printed.err]
        + [span.to_json() for span in spans]
    )
    for driver_text in ("RowLeak", "line one", "violates", "already exists", "[SQL:"):
        assert driver_text not in recorded

    summary = "[REDACTED] SQLSTATE 23505, constraint uq_card_front"
    assert response.status_code == 500
    assert f"sqlalchemy.exc.IntegrityError: {summary}" in logged
    assert logged.endswith(f": {summary}")
    assert f"in {wrap.__name__}\n" in logged
    [domain_span] = [span for span in spans if span.name == "ingest.batch"]
    [event] = domain_span.events
    attributes = event.attributes or {}
    assert domain_span.status.description == "[REDACTED]"
    assert attributes["exception.message"] == summary
    assert f"in {wrap.__name__}\n" in str(attributes["exception.stacktrace"])
