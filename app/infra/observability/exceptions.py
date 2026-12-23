import traceback
from collections.abc import Iterator
from types import TracebackType

from app.infra.observability.sensitive_names import REDACTED

DETAIL_LABEL = "DETAIL:  "


def _chain(error: BaseException) -> Iterator[BaseException]:
    pending: list[BaseException | None] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending += [current.__cause__, current.__context__]
        if isinstance(current, BaseExceptionGroup):
            pending += current.exceptions


def _without_postgres_details(text: str, error: BaseException) -> str:
    values = [getattr(link, "detail", None) for link in _chain(error)]
    details = {value for value in values if isinstance(value, str) and value}
    for detail in sorted(details, key=len, reverse=True):
        text = text.replace(f"{DETAIL_LABEL}{detail}", f"{DETAIL_LABEL}{REDACTED}")
    return text


def exception_message(error: BaseException) -> str:
    return _without_postgres_details(f"{type(error).__name__}: {error}", error)


def render_exception(
    exc_info: tuple[type[BaseException], BaseException, TracebackType | None],
) -> str:
    _, error, trace = exc_info
    text = "".join(traceback.format_exception(type(error), error, trace)).rstrip("\n")
    return _without_postgres_details(text, error)
