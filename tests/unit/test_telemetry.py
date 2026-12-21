import io

import pytest
from app import main
from app.config import Settings
from app.infra.db.engine import create_app_engine
from app.infra.observability.logging import LogConfig, configure_logging
from app.infra.observability.telemetry import (
    Telemetry,
    configure_telemetry,
    otlp_metric_reader,
    otlp_span_processor,
    without_query_or_userinfo,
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
def metric_reader() -> InMemoryMetricReader:
    return InMemoryMetricReader()


@pytest.fixture
def instrumented(
    enabled_settings: Settings,
    exporter: InMemorySpanExporter,
    metric_reader: InMemoryMetricReader,
    log_stream: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    def in_memory(app: FastAPI, engine: AsyncEngine, settings: Settings) -> Telemetry | None:
        return configure_telemetry(
            app,
            engine,
            settings,
            span_processor=SimpleSpanProcessor(exporter),
            metric_reader=metric_reader,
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


class StoppableProcessor(SimpleSpanProcessor):
    stopped = False

    def shutdown(self) -> None:
        self.stopped = True
        super().shutdown()


def exported_values(exporter: InMemorySpanExporter, reader: InMemoryMetricReader) -> str:
    values = [
        str(value)
        for span in exporter.get_finished_spans()
        for value in [span.name, *(span.attributes or {}).values()]
    ]
    data = reader.get_metrics_data()
    if data is not None:
        values.extend(
            str(value)
            for resource in data.resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
            for point in metric.data.data_points
            for value in (point.attributes or {}).values()
        )
    return " ".join(values)


async def test_ac5_span_urls_carry_neither_query_nor_userinfo(
    instrumented: FastAPI, exporter: InMemorySpanExporter, metric_reader: InMemoryMetricReader
) -> None:
    async with serve(instrumented) as http:
        response = await http.get(
            "/api/v1/healthz", params={"q": "CARDTEXT", "access_token": "TOK123"}
        )
        exported = exported_values(exporter, metric_reader)

    assert response.status_code == 200
    assert "CARDTEXT" not in exported
    assert "TOK123" not in exported
    server = next(span for span in exporter.get_finished_spans() if span.parent is None)
    attributes = server.attributes or {}
    assert attributes["http.url"] == "http://testserver/api/v1/healthz"
    assert attributes["http.target"] == "/api/v1/healthz"


def test_ac5_url_sanitiser_drops_userinfo_query_and_fragment() -> None:
    assert (
        without_query_or_userinfo("https://u:S3cretPw@h.example:8443/a/b?token=x#frag")
        == "https://h.example:8443/a/b"
    )
    assert without_query_or_userinfo("not a url") == "not a url"


def test_ac5_telemetry_shutdown_steps_run_independently(
    enabled_settings: Settings,
    exporter: InMemorySpanExporter,
    log_stream: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_logging(
        LogConfig(service=SERVICE_NAME, version=SERVICE_VERSION, env="ci", level="info"),
        stream=log_stream,
    )
    app = FastAPI()
    engine = create_app_engine(enabled_settings.database_url.get_secret_value())
    processor = StoppableProcessor(exporter)
    telemetry = configure_telemetry(
        app,
        engine,
        enabled_settings,
        span_processor=processor,
        metric_reader=InMemoryMetricReader(),
    )
    assert telemetry is not None

    def broken(self: object, **kwargs: object) -> None:
        raise RuntimeError("cannot uninstrument")

    monkeypatch.setattr(SQLAlchemyInstrumentor, "uninstrument", broken)
    telemetry.shutdown()
    monkeypatch.undo()

    assert not AsyncPGInstrumentor().is_instrumented_by_opentelemetry
    assert processor.stopped
    failures = [
        line for line in log_lines(log_stream) if line["event"] == "telemetry.shutdown_failed"
    ]
    assert [line["extra"] for line in failures] == [{"step": "sqlalchemy", "error": "RuntimeError"}]
    SQLAlchemyInstrumentor().uninstrument()
