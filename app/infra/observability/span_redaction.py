from typing import override

from opentelemetry.context import Context
from opentelemetry.sdk.trace import Event, ReadableSpan, Span, SpanProcessor
from opentelemetry.trace import Status
from opentelemetry.util.types import AnyValue

from app.infra.observability.redaction import scrub


def _scrubbed(value: AnyValue) -> AnyValue:
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, tuple):
        return tuple(_scrubbed(item) for item in value)
    return value


def _redacted_event(event: Event) -> Event:
    attributes = {key: _scrubbed(value) for key, value in (event.attributes or {}).items()}
    return Event(event.name, attributes, event.timestamp)


def _redacted_status(status: Status) -> Status:
    if status.description is None:
        return status
    return Status(status.status_code, scrub(status.description))


def redacted_span(span: ReadableSpan) -> ReadableSpan:
    if not span.events and span.status.description is None:
        return span
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=span.attributes,
        events=[_redacted_event(event) for event in span.events],
        links=span.links,
        kind=span.kind,
        status=_redacted_status(span.status),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class RedactingSpanProcessor(SpanProcessor):
    def __init__(self, delegate: SpanProcessor) -> None:
        self._delegate = delegate

    @override
    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        self._delegate.on_start(span, parent_context)

    @override
    def on_end(self, span: ReadableSpan) -> None:
        self._delegate.on_end(redacted_span(span))

    @override
    def shutdown(self) -> None:
        self._delegate.shutdown()

    @override
    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return self._delegate.force_flush(timeout_millis)
