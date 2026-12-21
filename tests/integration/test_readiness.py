import io

import pytest
from app import main
from app.config import Settings
from app.infra.observability.telemetry import Telemetry, configure_telemetry
from fastapi import FastAPI
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import serve
from tests.integration.conftest import DatabaseServer, _require_image

pytestmark = pytest.mark.anyio


@pytest.fixture
def database_settings(settings: Settings, database_server: DatabaseServer) -> Settings:
    return settings.model_copy(
        update={"database_url": type(settings.database_url)(database_server.url("myjcard_app"))}
    )


async def test_ac6_readyz_is_ok_when_the_database_answers(
    database_settings: Settings, log_stream: io.StringIO
) -> None:
    async with serve(main.create_app(database_settings)) as http:
        response = await http.get("/api/v1/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert database_settings.database_url.get_secret_value() not in log_stream.getvalue()


async def test_ac5_database_calls_are_traced_through_sqlalchemy_and_asyncpg(
    database_settings: Settings, monkeypatch: pytest.MonkeyPatch, log_stream: io.StringIO
) -> None:
    monkeypatch.delenv("OTEL_SDK_DISABLED")
    exporter = InMemorySpanExporter()

    def in_memory(app: FastAPI, engine: AsyncEngine, settings: Settings) -> Telemetry | None:
        return configure_telemetry(
            app,
            engine,
            settings,
            span_processor=SimpleSpanProcessor(exporter),
            metric_reader=InMemoryMetricReader(),
        )

    monkeypatch.setattr(main, "configure_telemetry", in_memory)
    enabled = database_settings.model_copy(update={"otel_sdk_disabled": False})

    async with serve(main.create_app(enabled)) as http:
        await http.get("/api/v1/readyz")

    spans = exporter.get_finished_spans()
    server = next(span for span in spans if span.parent is None)
    database = [span for span in spans if span.attributes.get("db.system") == "postgresql"]
    scopes = {span.instrumentation_scope.name for span in database if span.instrumentation_scope}
    assert {
        "opentelemetry.instrumentation.sqlalchemy",
        "opentelemetry.instrumentation.asyncpg",
    } <= scopes
    assert {span.context.trace_id for span in database} == {server.context.trace_id}


def test_ac8_missing_database_image_fails_with_build_instructions() -> None:
    with pytest.raises(pytest.fail.Exception, match="just check` in platform/db"):
        _require_image("myjcard-db:absent-for-test")
