import os
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Timer
from typing import Any, override
from urllib.parse import urlsplit, urlunsplit

import structlog
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricReader,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import (
    ALWAYS_ON,
    Decision,
    ParentBased,
    Sampler,
    SamplingResult,
)
from opentelemetry.trace import Link, Span, SpanKind
from opentelemetry.trace.span import TraceState
from opentelemetry.util.types import Attributes
from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.infra.observability.probes import is_container_probe
from app.infra.observability.quoted_data import database_error_field
from app.infra.observability.span_redaction import RedactingSpanProcessor
from app.version import SERVICE_NAME, SERVICE_VERSION

URL_ATTRIBUTES = ("http.url", "url.full")
TARGET_ATTRIBUTE = "http.target"
QUERY_ATTRIBUTE = "url.query"
METHOD_ATTRIBUTE = "http.request.method"
PATH_ATTRIBUTE = "url.path"
CLIENT_ATTRIBUTE = "client.address"
DATABASE_ERROR_ATTRIBUTES = {
    "db.response.status_code": "sqlstate",
    "myjcard.db.constraint": "constraint_name",
}
SEMCONV_STABILITY_OPT_IN = "OTEL_SEMCONV_STABILITY_OPT_IN"
STABLE_HTTP_SEMCONV = "http"
SHUTDOWN_SECONDS = 3

logger = structlog.get_logger()


def without_query_or_userinfo(url: str) -> str:
    parts = urlsplit(url)
    if not parts.scheme or not parts.hostname:
        return url
    host = f"{parts.hostname}:{parts.port}" if parts.port else parts.hostname
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def sanitize_server_span(span: Span, scope: dict[str, Any]) -> None:
    if not span.is_recording():
        return
    attributes = getattr(span, "attributes", None) or {}
    for key in URL_ATTRIBUTES:
        value = attributes.get(key)
        if isinstance(value, str):
            span.set_attribute(key, without_query_or_userinfo(value))
    if TARGET_ATTRIBUTE in attributes:
        span.set_attribute(TARGET_ATTRIBUTE, str(scope.get("path", "")))
    if QUERY_ATTRIBUTE in attributes:
        span.set_attribute(QUERY_ATTRIBUTE, "")


def describe_database_error(context: ExceptionContext) -> None:
    span = trace.get_current_span()
    for attribute, field in DATABASE_ERROR_ATTRIBUTES.items():
        value = database_error_field(context.original_exception, field)
        if value is not None:
            span.set_attribute(attribute, value)


class ContainerProbeSampler(Sampler):
    def __init__(self, delegate: Sampler) -> None:
        self._delegate = delegate

    @override
    def should_sample(
        self,
        parent_context: Context | None,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Attributes = None,
        links: Sequence[Link] | None = None,
        trace_state: TraceState | None = None,
    ) -> SamplingResult:
        if kind is SpanKind.SERVER and _is_untraced_probe(parent_context, attributes):
            return SamplingResult(Decision.DROP)
        return self._delegate.should_sample(
            parent_context, trace_id, name, kind, attributes, links, trace_state
        )

    @override
    def get_description(self) -> str:
        return f"ContainerProbeSampler{{{self._delegate.get_description()}}}"


def _is_untraced_probe(parent_context: Context | None, attributes: Attributes) -> bool:
    values = attributes or {}
    parent = trace.get_current_span(parent_context).get_span_context()
    return is_container_probe(
        values.get(METHOD_ATTRIBUTE),
        values.get(PATH_ATTRIBUTE),
        values.get(CLIENT_ATTRIBUTE),
        traced=parent.is_valid,
    )


def _attempt(step: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception as error:  # noqa: BLE001
        logger.warning("telemetry.shutdown_failed", step=step, error=type(error).__name__)


@dataclass(frozen=True)
class Telemetry:
    app: FastAPI
    tracer_provider: TracerProvider
    meter_provider: MeterProvider
    exporters: tuple[SpanExporter | MetricExporter, ...] = ()

    def shutdown(self) -> None:
        steps: tuple[tuple[str, Callable[[], object]], ...] = (
            ("fastapi", lambda: FastAPIInstrumentor.uninstrument_app(self.app)),
            ("sqlalchemy", lambda: SQLAlchemyInstrumentor().uninstrument()),
            ("asyncpg", lambda: AsyncPGInstrumentor().uninstrument()),
            ("tracer_provider", self.tracer_provider.shutdown),
            ("meter_provider", self.meter_provider.shutdown),
        )
        with self._exports_cut_after(SHUTDOWN_SECONDS):
            for step, action in steps:
                _attempt(step, action)

    @contextmanager
    def _exports_cut_after(self, seconds: float) -> Iterator[None]:
        timer = Timer(seconds, self._cut_exports)
        timer.daemon = True
        timer.start()
        try:
            yield
        finally:
            timer.cancel()

    def _cut_exports(self) -> None:
        logger.warning("telemetry.exports_cut")
        for exporter in self.exporters:
            _attempt(type(exporter).__name__, exporter.shutdown)


def configure_telemetry(
    app: FastAPI,
    engine: AsyncEngine,
    settings: Settings,
    span_processor: SpanProcessor | None = None,
    metric_reader: MetricReader | None = None,
) -> Telemetry | None:
    if settings.otel_sdk_disabled:
        return None
    os.environ[SEMCONV_STABILITY_OPT_IN] = STABLE_HTTP_SEMCONV
    resource = Resource.create(
        {
            "service.name": SERVICE_NAME,
            "service.version": SERVICE_VERSION,
            "deployment.environment.name": settings.env,
        }
    )
    tracer_provider = TracerProvider(
        resource=resource, sampler=ContainerProbeSampler(ParentBased(ALWAYS_ON))
    )
    exporters: list[SpanExporter | MetricExporter] = []
    if span_processor is None:
        span_exporter = OTLPSpanExporter()
        span_processor = BatchSpanProcessor(span_exporter)
        exporters.append(span_exporter)
    if metric_reader is None:
        metric_exporter = OTLPMetricExporter()
        metric_reader = PeriodicExportingMetricReader(metric_exporter)
        exporters.append(metric_exporter)
    tracer_provider.add_span_processor(RedactingSpanProcessor(span_processor))
    meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=tracer_provider,
        meter_provider=meter_provider,
        server_request_hook=sanitize_server_span,
    )
    SQLAlchemyInstrumentor().instrument(
        engine=engine.sync_engine, tracer_provider=tracer_provider, meter_provider=meter_provider
    )
    event.listen(engine.sync_engine, "handle_error", describe_database_error)
    AsyncPGInstrumentor().instrument(tracer_provider=tracer_provider)
    return Telemetry(app, tracer_provider, meter_provider, tuple(exporters))
