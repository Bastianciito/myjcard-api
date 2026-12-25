from typing import override

from opentelemetry.context import Context
from opentelemetry.sdk.trace import Event, ReadableSpan, Span, SpanProcessor
from opentelemetry.semconv.attributes.exception_attributes import (
    EXCEPTION_MESSAGE,
    EXCEPTION_STACKTRACE,
    EXCEPTION_TYPE,
)
from opentelemetry.trace import Status
from opentelemetry.util.types import AnyValue

from app.infra.observability.quoted_data import names_a_data_error
from app.infra.observability.redaction import scrub
from app.infra.observability.sensitive_names import REDACTED

DATABASE_SCOPES = frozenset(
    {"opentelemetry.instrumentation.asyncpg", "opentelemetry.instrumentation.sqlalchemy"}
)


def _scrubbed(value: AnyValue) -> AnyValue:
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, tuple):
        return tuple(_scrubbed(item) for item in value)
    return value


def _is_data_error(event: Event) -> bool:
    attributes = event.attributes or {}
    message = f"{attributes.get(EXCEPTION_TYPE)!s}: {attributes.get(EXCEPTION_MESSAGE)!s}"
    stacktrace = str(attributes.get(EXCEPTION_STACKTRACE))
    return names_a_data_error(message) or names_a_data_error(stacktrace)


def _redacted_event(event: Event) -> Event:
    attributes = dict(event.attributes or {})
    if _is_data_error(event):
        attributes |= {EXCEPTION_MESSAGE: REDACTED, EXCEPTION_STACKTRACE: REDACTED}
    scrubbed = {key: _scrubbed(value) for key, value in attributes.items()}
    return Event(event.name, scrubbed, event.timestamp)


def _redacted_status(span: ReadableSpan) -> Status:
    status = span.status
    if status.description is None:
        return status
    scope = span.instrumentation_scope
    from_the_database = scope is not None and scope.name in DATABASE_SCOPES
    if from_the_database or any(map(_is_data_error, span.events)):
        return Status(status.status_code, REDACTED)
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
        status=_redacted_status(span),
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
