import re
from collections.abc import Mapping
from typing import Any

from app.infra.observability.assignments import mask_assignments
from app.infra.observability.exceptions import exception_message
from app.infra.observability.json_documents import is_json_document, mask_json_document
from app.infra.observability.quoted_data import mask_quoted_data
from app.infra.observability.sensitive_names import REDACTED, TRUNCATED, is_sensitive

MAX_SCRUB_CHARS = 32_768
VALIDATION_INPUT = "input_value="
VALIDATION_TYPE = ", input_type="
HEADER_LINE = re.compile(
    r"(?i)(?<![\w-])((?:proxy-)?authorization|(?:set-)?cookie)(\s*+[:=]\s*+)[^\r\n]*+"
)
URL_USERINFO = re.compile(r"://([^\s/?#@:]*+)([:@])")
PERSONAL_ACCESS_TOKEN = re.compile(r"mjc_pat_[A-Za-z0-9_\-]++")
AUTH_SCHEME = re.compile(r"(?<![\w-])((?i:bearer)|Basic|Digest)\s++[^\s\"',;\\]++")
WHITESPACE = re.compile(r"\s")
LINE_BREAK = re.compile(r"[\r\n]")
POSTGRES_DETAIL = re.compile(r"DETAIL:\s*+(?!\[REDACTED\])")
ERROR_LOCATION = "loc"
JSON_SCALARS = (bool, int, float, type(None))


def _line_end(text: str, start: int) -> int:
    match = LINE_BREAK.search(text, start)
    return match.start() if match else len(text)


def _token_end(text: str, start: int) -> int:
    match = WHITESPACE.search(text, start)
    return match.start() if match else len(text)


def _mask_postgres_detail(text: str) -> str:
    match = POSTGRES_DETAIL.search(text)
    return f"{text[: match.end()]}{REDACTED}" if match else text


def _mask_validation_inputs(text: str) -> str:
    pieces: list[str] = []
    copied = position = 0
    while (start := text.find(VALIDATION_INPUT, position)) != -1:
        value_start = start + len(VALIDATION_INPUT)
        line_end = _line_end(text, value_start)
        type_at = text.rfind(VALIDATION_TYPE, value_start, line_end)
        pieces += [text[copied:value_start], REDACTED]
        copied = position = line_end if type_at == -1 else type_at
    pieces.append(text[copied:])
    return "".join(pieces)


def _mask_url_credentials(text: str) -> str:
    pieces: list[str] = []
    copied = position = 0
    while (match := URL_USERINFO.search(text, position)) is not None:
        user, delimiter = match.groups()
        position = match.end()
        if delimiter == "@":
            if user:
                pieces += [text[copied : match.start(1)], REDACTED]
                copied = match.end(1)
            continue
        token_end = _token_end(text, position)
        at = text.rfind("@", position, token_end)
        if at == -1:
            position = token_end
            continue
        pieces += [text[copied:position], REDACTED]
        copied = at
        position = at + 1
    pieces.append(text[copied:])
    return "".join(pieces)


def mask_secrets(value: str, *, truncated: bool = False) -> str:
    if is_json_document(value):
        return mask_json_document(value, mask_secrets)
    value = _mask_postgres_detail(mask_quoted_data(value))
    value = HEADER_LINE.sub(rf"\g<1>\g<2>{REDACTED}", value)
    value = _mask_validation_inputs(value)
    value = _mask_url_credentials(value)
    value = PERSONAL_ACCESS_TOKEN.sub(REDACTED, value)
    value = AUTH_SCHEME.sub(rf"\g<1> {REDACTED}", value)
    return mask_assignments(value, truncated=truncated)


def scrub(value: str) -> str:
    if len(value) <= MAX_SCRUB_CHARS:
        return mask_secrets(value)
    head = value[:MAX_SCRUB_CHARS]
    cut = max(head.rfind(separator) for separator in (" ", "\n", "\t", "\r"))
    return mask_secrets(head[: cut + 1], truncated=True) + TRUNCATED


def _text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, BaseException):
        return exception_message(value)
    return repr(value)


def _is_sensitive_pair(value: Any) -> bool:
    return len(value) == 2 and isinstance(value[0], str | bytes) and is_sensitive(_text(value[0]))


def _redact_item(name: object, value: Any) -> Any:
    if name == ERROR_LOCATION and isinstance(value, list | tuple):
        return [redact(part) for part in value]
    return redact(value)


def redact(value: Any) -> Any:
    if isinstance(value, JSON_SCALARS):
        return value
    if isinstance(value, Mapping):
        return {
            scrub(_text(key)): _redact_item(key, item)
            for key, item in value.items()
            if not is_sensitive(_text(key))
        }
    if isinstance(value, list | tuple):
        if _is_sensitive_pair(value):
            return [scrub(_text(value[0])), REDACTED]
        return [redact(item) for item in value]
    if isinstance(value, set | frozenset):
        return sorted(scrub(_text(item)) for item in value)
    return scrub(_text(value))
