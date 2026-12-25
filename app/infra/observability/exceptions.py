import traceback
from types import TracebackType

from app.infra.observability.quoted_data import chain, quotes_data, summary
from app.infra.observability.sensitive_names import REDACTED

DETAIL_LABEL = "DETAIL:  "
UNPRINTABLE = "<unprintable>"


def _without_postgres_details(text: str, error: BaseException) -> str:
    values = [getattr(link, "detail", None) for link in chain(error)]
    details = {value for value in values if isinstance(value, str) and value}
    for detail in sorted(details, key=len, reverse=True):
        text = text.replace(f"{DETAIL_LABEL}{detail}", f"{DETAIL_LABEL}{REDACTED}")
    return text


def _message(error: BaseException) -> str:
    try:
        return str(error)
    except Exception:  # noqa: BLE001
        return UNPRINTABLE


def exception_message(error: BaseException) -> str:
    message = summary(error) if quotes_data(error) else _message(error)
    return _without_postgres_details(f"{type(error).__name__}: {message}", error)


def _outline(error: BaseException) -> str:
    frames = [
        (frame.f_code.co_filename, line, frame.f_code.co_name, "")
        for frame, line in traceback.walk_tb(error.__traceback__)
    ]
    trace = "".join(traceback.StackSummary.from_list(frames).format())
    header = "Traceback (most recent call last):\n" if frames else ""
    name = f"{type(error).__module__}.{type(error).__qualname__}".removeprefix("builtins.")
    return f"{header}{trace}{name}: {summary(error)}"


def render_exception(
    exc_info: tuple[type[BaseException], BaseException, TracebackType | None],
) -> str:
    _, error, trace = exc_info
    if quotes_data(error):
        return "\n\n".join(map(_outline, reversed(list(chain(error)))))
    text = "".join(traceback.format_exception(type(error), error, trace)).rstrip("\n")
    return _without_postgres_details(text, error)
