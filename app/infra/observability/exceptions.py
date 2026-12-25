import traceback
from collections.abc import Iterator
from types import TracebackType

from app.infra.observability.quoted_data import below, quotes_data, summary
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


def _safe_messages(error: BaseException) -> dict[int, str]:
    links = list(_chain(error))
    hidden = {
        id(item): item for link in links if quotes_data(link) for item in (link, *below(link))
    }
    quoted = {text for item in hidden.values() for text in (str(item), *item.args) if text}

    def safe(link: BaseException) -> str:
        if id(link) in hidden:
            return summary(link)
        message = str(link)
        return REDACTED if any(str(text) in message for text in quoted) else message

    return {id(link): safe(link) for link in links}


def _without_postgres_details(text: str, error: BaseException) -> str:
    values = [getattr(link, "detail", None) for link in _chain(error)]
    details = {value for value in values if isinstance(value, str) and value}
    for detail in sorted(details, key=len, reverse=True):
        text = text.replace(f"{DETAIL_LABEL}{detail}", f"{DETAIL_LABEL}{REDACTED}")
    return text


def exception_message(error: BaseException) -> str:
    message = _safe_messages(error)[id(error)]
    return _without_postgres_details(f"{type(error).__name__}: {message}", error)


def _replace_messages(
    rendered: traceback.TracebackException, error: BaseException, messages: dict[int, str]
) -> None:
    pending: list[tuple[traceback.TracebackException | None, BaseException | None]] = [
        (rendered, error)
    ]
    while pending:
        shown, link = pending.pop()
        if shown is None or link is None:
            continue
        if messages[id(link)] != str(link):
            vars(shown).update(_str=messages[id(link)], __notes__=None)
        pending += [(shown.__cause__, link.__cause__), (shown.__context__, link.__context__)]
        if isinstance(link, BaseExceptionGroup):
            pending += zip(shown.exceptions or (), link.exceptions, strict=False)


def render_exception(
    exc_info: tuple[type[BaseException], BaseException, TracebackType | None],
) -> str:
    _, error, trace = exc_info
    rendered = traceback.TracebackException(type(error), error, trace)
    _replace_messages(rendered, error, _safe_messages(error))
    return _without_postgres_details("".join(rendered.format()).rstrip("\n"), error)
