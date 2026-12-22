import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import structlog
from fastapi import FastAPI
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.asyncpg import AsyncPGInstrumentor
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.version import SERVICE_NAME, SERVICE_VERSION

URL_ATTRIBUTES = ("http.url", "url.full")
TARGET_ATTRIBUTE = "http.target"
QUERY_ATTRIBUTE = "url.query"
SEMCONV_STABILITY_OPT_IN = "OTEL_SEMCONV_STABILITY_OPT_IN"
STABLE_HTTP_SEMCONV = "http"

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


@dataclass(frozen=True)
class Telemetry:
    app: FastAPI
    tracer_provider: TracerProvider
    meter_provider: MeterProvider

    def shutdown(self) -> None:
        steps: tuple[tuple[str, Callable[[], object]], ...] = (
            ("fastapi", lambda: FastAPIInstrumentor.uninstrument_app(self.app)),
            ("sqlalchemy", lambda: SQLAlchemyInstrumentor().uninstrument()),
            ("asyncpg", lambda: AsyncPGInstrumentor().uninstrument()),
            ("tracer_provider", self.tracer_provider.shutdown),
            ("meter_provider", self.meter_provider.shutdown),
        )
        for step, action in steps:
            try:
                action()
            except Exception as error:  # noqa: BLE001
                logger.warning("telemetry.shutdown_failed", step=step, error=type(error).__name__)


def otlp_span_processor() -> SpanProcessor:
    return BatchSpanProcessor(OTLPSpanExporter())


def otlp_metric_reader() -> MetricReader:
    return PeriodicExportingMetricReader(OTLPMetricExporter())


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
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(span_processor or otlp_span_processor())
    meter_provider = MeterProvider(
        resource=resource, metric_readers=[metric_reader or otlp_metric_reader()]
    )
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=tracer_provider,
        meter_provider=meter_provider,
        server_request_hook=sanitize_server_span,
    )
    SQLAlchemyInstrumentor().instrument(
        engine=engine.sync_engine, tracer_provider=tracer_provider, meter_provider=meter_provider
    )
    AsyncPGInstrumentor().instrument(tracer_provider=tracer_provider)
    return Telemetry(app=app, tracer_provider=tracer_provider, meter_provider=meter_provider)
