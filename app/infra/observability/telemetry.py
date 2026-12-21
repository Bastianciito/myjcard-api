from dataclasses import dataclass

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
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import Settings
from app.version import SERVICE_NAME, SERVICE_VERSION


@dataclass(frozen=True)
class Telemetry:
    app: FastAPI
    tracer_provider: TracerProvider
    meter_provider: MeterProvider

    def shutdown(self) -> None:
        FastAPIInstrumentor.uninstrument_app(self.app)
        SQLAlchemyInstrumentor().uninstrument()
        AsyncPGInstrumentor().uninstrument()
        self.tracer_provider.shutdown()
        self.meter_provider.shutdown()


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
        app, tracer_provider=tracer_provider, meter_provider=meter_provider
    )
    SQLAlchemyInstrumentor().instrument(
        engine=engine.sync_engine, tracer_provider=tracer_provider, meter_provider=meter_provider
    )
    AsyncPGInstrumentor().instrument(tracer_provider=tracer_provider)
    return Telemetry(app=app, tracer_provider=tracer_provider, meter_provider=meter_provider)
