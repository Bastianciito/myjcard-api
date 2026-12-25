import sys
from typing import override

from opentelemetry.context import Context
from opentelemetry.sdk.trace import Event, ReadableSpan, Span, SpanProcessor
from opentelemetry.semconv.attributes.exception_attributes import (
    EXCEPTION_MESSAGE,
    EXCEPTION_STACKTRACE,
)
from opentelemetry.trace import Status, StatusCode
from opentelemetry.util.types import AnyValue, Attributes

from app.infra.observability.exceptions import render_exception
from app.infra.observability.quoted_data import quotes_data, summary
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


def _record_without_quoted_data(span: Span) -> None:
    record = span.record_exception

    def record_exception(
        exception: BaseException,
        attributes: Attributes = None,
        timestamp: int | None = None,
        escaped: bool = False,  # noqa: FBT001, FBT002
    ) -> None:
        if quotes_data(exception):
            exc_info = (type(exception), exception, exception.__traceback__)
            attributes = {
                **(attributes or {}),
                EXCEPTION_MESSAGE: summary(exception),
                EXCEPTION_STACKTRACE: render_exception(exc_info),
            }
        record(exception, attributes, timestamp, escaped)

    vars(span)["record_exception"] = record_exception


def _describe_without_quoted_data(span: Span) -> None:
    describe = span.set_status

    def set_status(status: Status | StatusCode, description: str | None = None) -> None:
        error = sys.exception()
        if error is not None and quotes_data(error):
            code = status.status_code if isinstance(status, Status) else status
            status, description = Status(code, REDACTED if code is StatusCode.ERROR else None), None
        describe(status, description)

    vars(span)["set_status"] = set_status


def _hides_its_message(event: Event) -> bool:
    return str((event.attributes or {}).get(EXCEPTION_MESSAGE)).startswith(REDACTED)


def _redacted_event(event: Event) -> Event:
    attributes = {key: _scrubbed(value) for key, value in (event.attributes or {}).items()}
    return Event(event.name, attributes, event.timestamp)


def _redacted_status(span: ReadableSpan) -> Status:
    status = span.status
    if status.description is None:
        return status
    scope = span.instrumentation_scope
    from_the_database = scope is not None and scope.name in DATABASE_SCOPES
    if from_the_database or any(map(_hides_its_message, span.events)):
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
        _record_without_quoted_data(span)
        _describe_without_quoted_data(span)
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
