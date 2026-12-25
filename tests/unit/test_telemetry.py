import io
import os
import threading
from typing import Any

import pytest
from app import main
from app.config import Settings
from app.infra.db.engine import create_app_engine
from app.infra.observability import telemetry as telemetry_module
from app.infra.observability.logging import LogConfig, configure_logging
from app.infra.observability.telemetry import (
    ContainerProbeSampler,
    Telemetry,
    configure_telemetry,
    sanitize_server_span,
    without_query_or_userinfo,
)
from app.version import SERVICE_NAME, SERVICE_VERSION
from fastapi import FastAPI
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation._semconv import _OpenTelemetrySemanticConventionStability
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON, Decision, ParentBased
from opentelemetry.trace import INVALID_SPAN, SpanKind
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import LOOPBACK_CLIENT, NETWORK_CLIENT, log_lines, serve

pytestmark = pytest.mark.anyio


@pytest.fixture
def enabled_settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.delenv("OTEL_SDK_DISABLED")
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", "")
    stability = _OpenTelemetrySemanticConventionStability
    monkeypatch.setattr(stability, "_initialized", False)
    monkeypatch.setattr(stability, "_OTEL_SEMCONV_STABILITY_SIGNAL_MAPPING", {})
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


async def test_ac5_default_exporters_are_otlp_grpc(
    enabled_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "1")
    app = FastAPI()
    engine = create_app_engine(enabled_settings.database_url.get_secret_value())

    telemetry = configure_telemetry(app, engine, enabled_settings)

    assert telemetry is not None
    try:
        spans, metrics = telemetry.exporters
        assert isinstance(spans, OTLPSpanExporter)
        assert isinstance(metrics, OTLPMetricExporter)
    finally:
        telemetry.shutdown()
        await engine.dispose()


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


async def test_ac_wp008_a_stop_in_time_leaves_no_timer_behind(instrumented: FastAPI) -> None:
    before = set(threading.enumerate())
    async with serve(instrumented):
        pass

    new = set(threading.enumerate()) - before
    timers = [thread for thread in new if isinstance(thread, threading.Timer)]
    for timer in timers:
        timer.join(timeout=1)
    assert not any(timer.is_alive() for timer in timers)


class BrokenExporter(InMemorySpanExporter):
    def shutdown(self) -> None:
        raise RuntimeError("cannot stop")


class EndingExporter(InMemorySpanExporter):
    def __init__(self) -> None:
        super().__init__()
        self.ended = threading.Event()

    def shutdown(self) -> None:
        self.ended.set()


class WaitingProcessor(SpanProcessor):
    def __init__(self, ended: threading.Event) -> None:
        self.ended = ended
        self.was_cut = False

    def shutdown(self) -> None:
        self.was_cut = self.ended.wait(timeout=5)


async def test_ac_wp008_an_exporter_that_cannot_stop_does_not_save_the_next_one(
    log_stream: io.StringIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure_logging(LogConfig(service="x", version="1", env="ci", level="info"), log_stream)
    monkeypatch.setattr(telemetry_module, "SHUTDOWN_SECONDS", 0.01)
    last = EndingExporter()
    processor = WaitingProcessor(last.ended)
    provider = TracerProvider()
    provider.add_span_processor(processor)

    Telemetry(FastAPI(), provider, MeterProvider(), (BrokenExporter(), last)).shutdown()

    assert processor.was_cut
    [failure] = [
        line for line in log_lines(log_stream) if line["event"] == "telemetry.shutdown_failed"
    ]
    assert failure["extra"] == {"step": "BrokenExporter", "error": "RuntimeError"}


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
    assert attributes["url.path"] == "/api/v1/healthz"
    assert attributes.get("url.query", "") == ""
    assert "http.url" not in attributes
    assert "http.target" not in attributes


def test_ac5_server_span_hook_also_sanitises_the_legacy_url_attributes(
    exporter: InMemorySpanExporter,
) -> None:
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    span = provider.get_tracer("test").start_span(
        "GET /x",
        attributes={
            "http.url": "https://u:S3cretPw@h/x?q=CARDTEXT",
            "url.full": "https://h/x?q=CARDTEXT",
            "http.target": "/x?q=CARDTEXT",
            "url.query": "q=CARDTEXT",
        },
    )

    sanitize_server_span(span, {"path": "/x"})
    span.end()

    [finished] = exporter.get_finished_spans()
    assert dict(finished.attributes or {}) == {
        "http.url": "https://h/x",
        "url.full": "https://h/x",
        "http.target": "/x",
        "url.query": "",
    }
    provider.shutdown()


def test_ac5_server_span_hook_ignores_spans_that_are_not_recording() -> None:
    sanitize_server_span(INVALID_SPAN, {"path": "/x"})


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


def exported_metrics(reader: InMemoryMetricReader) -> dict[str, tuple[str, set[str]]]:
    data = reader.get_metrics_data()
    assert data is not None
    return {
        metric.name: (
            metric.unit or "",
            {key for point in metric.data.data_points for key in (point.attributes or {})},
        )
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }


async def test_ac9_http_server_metrics_use_the_stable_names_of_the_spec(
    instrumented: FastAPI, metric_reader: InMemoryMetricReader
) -> None:
    async with serve(instrumented) as http:
        await http.get("/api/v1/healthz")
        metrics = exported_metrics(metric_reader)

    assert "http.server.duration" not in metrics
    unit, attributes = metrics["http.server.request.duration"]
    assert unit == "s"
    assert {"http.route", "http.request.method", "http.response.status_code"} <= attributes


async def test_ac9_telemetry_opts_in_to_the_stable_http_semantic_conventions(
    instrumented: FastAPI,
) -> None:
    assert os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] == "http"


TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
INCOMING_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"


def request_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [line for line in log_lines(stream) if line["event"] == "http.request"]


async def test_ac10_container_probe_emits_no_span_and_no_log_line(
    instrumented: FastAPI, exporter: InMemorySpanExporter, log_stream: io.StringIO
) -> None:
    async with serve(instrumented, client=LOOPBACK_CLIENT) as http:
        response = await http.get("/api/v1/healthz")

    assert response.status_code == 200
    assert exporter.get_finished_spans() == ()
    assert request_lines(log_stream) == []


async def test_ac10_network_healthz_request_is_logged_and_traced_with_the_same_trace_id(
    instrumented: FastAPI, exporter: InMemorySpanExporter, log_stream: io.StringIO
) -> None:
    async with serve(instrumented, client=NETWORK_CLIENT) as http:
        await http.get("/api/v1/healthz")

    server = next(span for span in exporter.get_finished_spans() if span.parent is None)
    [line] = request_lines(log_stream)
    assert server.name == "GET /api/v1/healthz"
    assert line["trace_id"] == format(server.context.trace_id, "032x")


async def test_ac10_loopback_healthz_with_traceparent_is_traced_in_the_incoming_trace(
    instrumented: FastAPI, exporter: InMemorySpanExporter, log_stream: io.StringIO
) -> None:
    async with serve(instrumented, client=LOOPBACK_CLIENT) as http:
        await http.get("/api/v1/healthz", headers={"traceparent": TRACEPARENT})

    spans = exporter.get_finished_spans()
    assert spans
    assert {format(span.context.trace_id, "032x") for span in spans} == {INCOMING_TRACE_ID}
    [line] = request_lines(log_stream)
    assert line["trace_id"] == INCOMING_TRACE_ID


async def test_ac10_malformed_traceparent_from_loopback_is_treated_as_a_probe(
    instrumented: FastAPI, exporter: InMemorySpanExporter, log_stream: io.StringIO
) -> None:
    async with serve(instrumented, client=LOOPBACK_CLIENT) as http:
        await http.get("/api/v1/healthz", headers={"traceparent": "00-garbage"})

    assert exporter.get_finished_spans() == ()
    assert request_lines(log_stream) == []


async def test_ac10_other_loopback_routes_are_traced(
    instrumented: FastAPI, exporter: InMemorySpanExporter
) -> None:
    async with serve(instrumented, client=LOOPBACK_CLIENT) as http:
        await http.get("/missing")

    assert any(span.parent is None for span in exporter.get_finished_spans())


def test_ac10_probe_sampler_delegates_everything_else() -> None:
    sampler = ContainerProbeSampler(ParentBased(ALWAYS_OFF))
    probe = {"http.request.method": "GET", "url.path": "/api/v1/healthz", "client.address": "::1"}

    assert sampler.should_sample(None, 1, "GET", SpanKind.SERVER, probe).decision is Decision.DROP
    assert sampler.should_sample(None, 1, "x", SpanKind.INTERNAL, probe).decision is Decision.DROP
    always = ContainerProbeSampler(ParentBased(ALWAYS_ON))
    internal = always.should_sample(None, 1, "x", SpanKind.INTERNAL, probe)
    network = always.should_sample(
        None, 1, "GET", SpanKind.SERVER, {**probe, "client.address": "172.18.0.4"}
    )
    assert internal.decision is Decision.RECORD_AND_SAMPLE
    assert network.decision is Decision.RECORD_AND_SAMPLE
    assert always.should_sample(None, 1, "GET", SpanKind.SERVER).decision is (
        Decision.RECORD_AND_SAMPLE
    )
    assert (
        always.get_description()
        == f"ContainerProbeSampler{{{ParentBased(ALWAYS_ON).get_description()}}}"
    )


def test_ac10_tracer_provider_samples_everything_except_container_probes(
    enabled_settings: Settings, exporter: InMemorySpanExporter
) -> None:
    app = FastAPI()
    engine = create_app_engine(enabled_settings.database_url.get_secret_value())
    telemetry = configure_telemetry(
        app,
        engine,
        enabled_settings,
        span_processor=SimpleSpanProcessor(exporter),
        metric_reader=InMemoryMetricReader(),
    )
    assert telemetry is not None
    try:
        sampler = telemetry.tracer_provider.sampler
        assert isinstance(sampler, ContainerProbeSampler)
        assert sampler.get_description() == (
            f"ContainerProbeSampler{{{ParentBased(ALWAYS_ON).get_description()}}}"
        )
    finally:
        telemetry.shutdown()
