import re
from collections.abc import Iterator, Sequence
from contextlib import suppress
from contextvars import ContextVar
from typing import TypeIs

from fastapi.exceptions import ValidationException
from pydantic import ValidationError

from app.infra.observability.sensitive_names import REDACTED, TRUNCATED

DATABASE_PACKAGES = frozenset({"asyncpg", "sqlalchemy"})
OWN_PACKAGE = "app"
HIDDEN_MARK = "__myjcard_hidden_message__"
UNPRINTABLE = "<unprintable>"

ordinary_messages_hidden = ContextVar("ordinary_messages_hidden", default=False)
MAX_REPORTED_ERRORS = 20
MAX_LOCATION_PARTS = 8
MAX_NAME_CHARS = 64
CLASS_PATH = r"(?:\.[a-z_]\w*+)*+(?:\.[A-Z]\w*+)++"
ERROR_TEXT = re.compile(
    rf"(?:\((?:builtins|asyncpg|sqlalchemy){CLASS_PATH}\)"
    rf"|<class 'asyncpg{CLASS_PATH}'>:"
    rf"|(?<![\w.])(?:asyncpg|sqlalchemy|pydantic_core){CLASS_PATH}:"
    r"|(?<![\w.])fastapi\.exceptions\.(?:Request|WebSocketRequest|Response)ValidationError:"
    r") (?!\[REDACTED\])"
)


def chain(error: BaseException) -> Iterator[BaseException]:
    pending: list[BaseException | None] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending += [current.__context__, current.__cause__]
        if isinstance(current, BaseExceptionGroup):
            pending += current.exceptions


def is_database_error(error: BaseException) -> bool:
    packages = {base.__module__.partition(".")[0] for base in type(error).__mro__}
    return not DATABASE_PACKAGES.isdisjoint(packages)


def _is_validation_error(error: BaseException) -> TypeIs[ValidationError | ValidationException]:
    return isinstance(error, ValidationError | ValidationException)


def _holds_data(error: BaseException) -> bool:
    return is_database_error(error) or _is_validation_error(error)


def _is_own(error: BaseException) -> bool:
    return type(error).__module__.partition(".")[0] == OWN_PACKAGE


def _is_hidden_ordinary(error: BaseException) -> bool:
    hidden = ordinary_messages_hidden.get() or getattr(error, HIDDEN_MARK, False)
    return bool(hidden) and not _is_own(error)


def hide_messages_of(error: BaseException) -> None:
    for link in chain(error):
        with suppress(AttributeError, TypeError):
            setattr(link, HIDDEN_MARK, True)


def quotes_data(error: BaseException) -> bool:
    return any(_holds_data(link) or _is_hidden_ordinary(link) for link in chain(error))


def message_of(error: BaseException) -> str:
    try:
        return str(error)
    except Exception:  # noqa: BLE001
        return UNPRINTABLE


def database_error_field(error: BaseException, name: str) -> str | None:
    for link in filter(is_database_error, chain(error)):
        value = getattr(link, name, None)
        if isinstance(value, str) and value:
            return value
    return None


def _location(parts: Sequence[object]) -> str:
    names = [str(part) for part in parts[:MAX_LOCATION_PARTS]]
    return ".".join(name if len(name) <= MAX_NAME_CHARS else TRUNCATED for name in names)


def _validation_summary(error: ValidationError | ValidationException) -> str:
    errors = error.errors()
    reported = [
        f"{detail['type']} at {_location(detail['loc'])}" for detail in errors[:MAX_REPORTED_ERRORS]
    ]
    return f"{REDACTED} {len(errors)} errors: {', '.join(reported)}"


def summary(error: BaseException) -> str:
    if _is_validation_error(error):
        return _validation_summary(error)
    if _is_own(error) and not any(map(_holds_data, chain(error))):
        return message_of(error)
    sqlstate = database_error_field(error, "sqlstate")
    constraint = database_error_field(error, "constraint_name")
    details = [sqlstate and f"SQLSTATE {sqlstate}", constraint and f"constraint {constraint}"]
    return " ".join([REDACTED, ", ".join(filter(None, details))]).rstrip()


def mask_quoted_data(text: str) -> str:
    match = ERROR_TEXT.search(text)
    return text if match is None else f"{text[: match.end()]}{REDACTED}"
