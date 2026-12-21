import io

import pytest
from app import main
from app.config import Settings
from app.infra.db.engine import create_app_engine
from app.infra.observability.telemetry import (
    Telemetry,
    configure_telemetry,
    otlp_metric_reader,
    otlp_span_processor,
)
from app.version import SERVICE_NAME, SERVICE_VERSION
from fastapi import FastAPI
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import log_lines, serve

pytestmark = pytest.mark.anyio


@pytest.fixture
def enabled_settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.delenv("OTEL_SDK_DISABLED")
    return settings.model_copy(update={"otel_sdk_disabled": False})


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def instrumented(
    enabled_settings: Settings,
    exporter: InMemorySpanExporter,
    log_stream: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    def in_memory(app: FastAPI, engine: AsyncEngine, settings: Settings) -> Telemetry | None:
        return configure_telemetry(
            app,
            engine,
            settings,
            span_processor=SimpleSpanProcessor(exporter),
            metric_reader=InMemoryMetricReader(),
        )

    monkeypatch.setattr(main, "configure_telemetry", in_memory)
    return main.create_app(enabled_settings)


async def test_ac5_otel_sdk_disabled_installs_no_instrumentation(settings: Settings) -> None:
    app = main.create_app(settings)

    assert app.state.telemetry is None
    assert not SQLAlchemyInstrumentor().is_instrumented_by_opentelemetry
    assert not AsyncPGInstrumentor().is_instrumented_by_opentelemetry
    assert not getattr(app, "_is_instrumented_by_opentelemetry", False)


async def test_ac5_enabled_telemetry_traces_requests_with_the_service_resource(
    instrumented: FastAPI, exporter: InMemorySpanExporter, log_stream: io.StringIO
) -> None:
    async with serve(instrumented) as http:
        assert SQLAlchemyInstrumentor().is_instrumented_by_opentelemetry
        assert AsyncPGInstrumentor().is_instrumented_by_opentelemetry
        await http.get("/api/v1/healthz")

    server = next(span for span in exporter.get_finished_spans() if span.parent is None)
    assert server.name == "GET /api/v1/healthz"
    assert server.resource.attributes["service.name"] == SERVICE_NAME
    assert server.resource.attributes["service.version"] == SERVICE_VERSION
    assert server.resource.attributes["deployment.environment.name"] == "local"
    [request] = [line for line in log_lines(log_stream) if line["event"] == "http.request"]
    assert request["trace_id"] == format(server.context.trace_id, "032x")
    assert len(str(request["span_id"])) == 16


async def test_ac5_shutdown_removes_the_instrumentation(instrumented: FastAPI) -> None:
    async with serve(instrumented):
        pass

    assert not SQLAlchemyInstrumentor().is_instrumented_by_opentelemetry
    assert not AsyncPGInstrumentor().is_instrumented_by_opentelemetry


async def test_ac5_default_exporters_are_otlp_grpc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "1")
    processor = otlp_span_processor()
    reader = otlp_metric_reader()
    try:
        assert isinstance(processor, BatchSpanProcessor)
        assert isinstance(reader, PeriodicExportingMetricReader)
    finally:
        processor.shutdown()
        reader.shutdown(timeout_millis=1000)


async def test_ac5_configure_telemetry_uses_otlp_when_nothing_is_injected(
    enabled_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "1")
    app = FastAPI()
    engine = create_app_engine(enabled_settings.database_url.get_secret_value())

    telemetry = configure_telemetry(app, engine, enabled_settings)

    assert telemetry is not None
    telemetry.shutdown()
    await engine.dispose()
