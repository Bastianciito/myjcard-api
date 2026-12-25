import re
from collections.abc import Iterator

from fastapi.exceptions import ValidationException
from pydantic import ValidationError

from app.infra.observability.sensitive_names import REDACTED

DATABASE_PACKAGES = frozenset({"asyncpg", "sqlalchemy"})
MAX_REPORTED_ERRORS = 20
MAX_LOCATION_CHARS = 200
CLASS_PATH = r"(?:\.[a-z_]\w*+)*+(?:\.[A-Z]\w*+)++"
ERROR_TEXT = re.compile(
    rf"(?:\((?:builtins|asyncpg|sqlalchemy){CLASS_PATH}\)"
    rf"|<class 'asyncpg{CLASS_PATH}'>:"
    rf"|(?<![\w.])(?:asyncpg|sqlalchemy|pydantic_core){CLASS_PATH}:"
    r"|(?<![\w.])fastapi\.exceptions\.(?:Request|WebSocketRequest|Response)ValidationError:"
    r") (?!\[REDACTED\])"
)


def below(error: BaseException) -> Iterator[BaseException]:
    pending = [error.__context__, error.__cause__]
    seen = {id(error)}
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending += [current.__context__, current.__cause__]


def is_database_error(error: BaseException) -> bool:
    packages = {base.__module__.partition(".")[0] for base in type(error).__mro__}
    return not DATABASE_PACKAGES.isdisjoint(packages)


def quotes_data(error: BaseException) -> bool:
    return is_database_error(error) or isinstance(error, ValidationError | ValidationException)


def database_error_field(error: BaseException, name: str) -> str | None:
    for link in (error, *below(error)):
        value = getattr(link, name, None) if is_database_error(link) else None
        if isinstance(value, str) and value:
            return value
    return None


def _validation_summary(error: ValidationError | ValidationException) -> str:
    errors = error.errors()
    reported = [
        f"{detail['type']} at {'.'.join(map(str, detail['loc']))[:MAX_LOCATION_CHARS]}"
        for detail in errors[:MAX_REPORTED_ERRORS]
    ]
    return f"{REDACTED} {len(errors)} errors: {', '.join(reported)}"


def summary(error: BaseException) -> str:
    if isinstance(error, ValidationError | ValidationException):
        return _validation_summary(error)
    if not is_database_error(error):
        return REDACTED
    sqlstate = database_error_field(error, "sqlstate")
    constraint = database_error_field(error, "constraint_name")
    details = [sqlstate and f"SQLSTATE {sqlstate}", constraint and f"constraint {constraint}"]
    return " ".join([REDACTED, ", ".join(filter(None, details))]).rstrip()


def names_a_data_error(text: str) -> bool:
    return ERROR_TEXT.search(text) is not None


def mask_quoted_data(text: str) -> str:
    match = ERROR_TEXT.search(text)
    return text if match is None else f"{text[: match.end()]}{REDACTED}"
