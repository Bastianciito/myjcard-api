from collections.abc import Iterator

import asyncpg
import pytest
from app.infra.observability.span_redaction import RedactingSpanProcessor
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Link, Status, StatusCode, Tracer

LEAKY = 'violates "uq_x"\nDETAIL:  Key (x)=(SpanRow1) already exists.\npassword=SpanPw1'


class RecordingProcessor(SpanProcessor):
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.ended: list[ReadableSpan] = []

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        self.calls.append(f"on_start:{span.name}:{parent_context}")

    def on_end(self, span: ReadableSpan) -> None:
        self.ended.append(span)

    def shutdown(self) -> None:
        self.calls.append("shutdown")

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        self.calls.append(f"force_flush:{timeout_millis}")
        return False


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def tracer(exporter: InMemorySpanExporter) -> Iterator[Tracer]:
    provider = TracerProvider()
    provider.add_span_processor(RedactingSpanProcessor(SimpleSpanProcessor(exporter)))
    yield provider.get_tracer("test", "1.0")
    provider.shutdown()


def test_ac8_span_status_and_exception_event_carry_no_secret_or_row_content(
    tracer: Tracer, exporter: InMemorySpanExporter
) -> None:
    with pytest.raises(RuntimeError), tracer.start_as_current_span("ingest.batch"):
        raise RuntimeError(LEAKY)

    [span] = exporter.get_finished_spans()
    assert "SpanRow1" not in span.to_json()
    assert "SpanPw1" not in span.to_json()
    assert span.status.status_code is StatusCode.ERROR
    assert str(span.status.description).startswith('RuntimeError: violates "uq_x"')
    [event] = span.events
    attributes = event.attributes or {}
    assert event.name == "exception"
    assert attributes["exception.type"] == "RuntimeError"
    assert 'violates "uq_x"' in str(attributes["exception.message"])
    assert "Traceback" in str(attributes["exception.stacktrace"])


def test_ac8_redacted_span_keeps_every_other_field(
    tracer: Tracer, exporter: InMemorySpanExporter
) -> None:
    with tracer.start_as_current_span("parent") as parent:
        link = Link(parent.get_span_context())
        span = tracer.start_span("child", attributes={"rating": 3}, links=[link])
        span.add_event("retry", {"count": 2, "reasons": ("password=SpanPw1", "slow")}, timestamp=7)
        span.set_status(Status(StatusCode.ERROR, LEAKY))
        span.end()

    child, finished_parent = exporter.get_finished_spans()
    assert isinstance(span, ReadableSpan)
    for field in (
        "name",
        "context",
        "parent",
        "resource",
        "links",
        "kind",
        "start_time",
        "end_time",
        "instrumentation_scope",
    ):
        assert getattr(child, field) == getattr(span, field)
    assert child.parent == finished_parent.context
    assert dict(child.attributes or {}) == {"rating": 3}
    [event] = child.events
    assert event.timestamp == 7
    assert dict(event.attributes or {}) == {
        "count": 2,
        "reasons": ("password=[REDACTED]", "slow"),
    }


def test_ac8_processor_forwards_the_lifecycle_and_clean_spans_untouched() -> None:
    delegate = RecordingProcessor()
    provider = TracerProvider()
    provider.add_span_processor(RedactingSpanProcessor(delegate))
    span = provider.get_tracer("test").start_span("clean")

    span.end()
    flushed = provider.force_flush(5000)
    provider.shutdown()

    assert delegate.ended[0].name == "clean"
    assert not flushed
    assert delegate.calls[0] == "on_start:clean:None"
    assert delegate.calls[1].startswith("force_flush:")
    assert delegate.calls[2] == "shutdown"


def test_ac_wp008_an_error_caused_by_the_database_keeps_only_its_class(
    tracer: Tracer, exporter: InMemorySpanExporter
) -> None:
    def fail() -> None:
        try:
            raise asyncpg.DataError("invalid input: 'SpanRow1'")
        except asyncpg.DataError as error:
            raise RuntimeError(f"adapter: {error}") from error

    with pytest.raises(RuntimeError), tracer.start_as_current_span("ingest.batch"):
        fail()

    [span] = exporter.get_finished_spans()
    [event] = span.events
    assert "SpanRow1" not in span.to_json()
    assert (event.attributes or {})["exception.type"] == "RuntimeError"


def test_ac_wp008_a_span_hides_an_error_whose_database_context_is_suppressed(
    tracer: Tracer, exporter: InMemorySpanExporter
) -> None:
    def fail() -> None:
        try:
            raise asyncpg.DataError("invalid input: 'SpanRow1'")
        except asyncpg.DataError as error:
            raise RuntimeError(f"adapter: {error}") from None

    with pytest.raises(RuntimeError), tracer.start_as_current_span("ingest.batch"):
        fail()

    [span] = exporter.get_finished_spans()
    [event] = span.events
    attributes = event.attributes or {}
    assert "SpanRow1" not in span.to_json()
    assert span.status.description == "[REDACTED]"
    assert attributes["exception.type"] == "RuntimeError"
    assert attributes["exception.message"] == "[REDACTED] SQLSTATE 22000"
    assert "in fail\n" in str(attributes["exception.stacktrace"])


def test_ac_wp008_the_status_is_hidden_when_the_span_does_not_record_the_error(
    tracer: Tracer, exporter: InMemorySpanExporter
) -> None:
    def fail() -> None:
        try:
            raise asyncpg.DataError("invalid input: 'SpanRow1'")
        except asyncpg.DataError as error:
            raise RuntimeError(f"adapter: {error}") from None

    with (
        pytest.raises(RuntimeError),
        tracer.start_as_current_span("ingest.batch", record_exception=False),
    ):
        fail()

    [span] = exporter.get_finished_spans()
    assert span.events == ()
    assert (span.status.status_code, span.status.description) == (StatusCode.ERROR, "[REDACTED]")


def test_ac_wp008_handling_a_database_error_does_not_change_a_good_status(
    tracer: Tracer, exporter: InMemorySpanExporter
) -> None:
    with tracer.start_as_current_span("ingest.batch") as span:
        try:
            raise asyncpg.DataError("invalid input: 'SpanRow1'")
        except asyncpg.DataError:
            span.set_status(StatusCode.OK)

    [finished] = exporter.get_finished_spans()
    assert finished.status.status_code is StatusCode.OK


@pytest.mark.parametrize("library", ["asyncpg", "sqlalchemy"])
def test_ac_wp008_database_instrumentation_never_describes_its_failure(
    exporter: InMemorySpanExporter, library: str
) -> None:
    provider = TracerProvider()
    provider.add_span_processor(RedactingSpanProcessor(SimpleSpanProcessor(exporter)))
    span = provider.get_tracer(f"opentelemetry.instrumentation.{library}").start_span("SELECT")

    span.set_status(Status(StatusCode.ERROR, "invalid UUID 'SpanRow1'"))
    span.end()

    assert exporter.get_finished_spans()[0].status.description == "[REDACTED]"
