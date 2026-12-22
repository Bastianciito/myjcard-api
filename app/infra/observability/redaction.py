import re
from collections.abc import Mapping
from typing import Any

REDACTED = "[REDACTED]"
TRUNCATED = "[TRUNCATED]"
MAX_SCRUB_CHARS = 32_768
SENSITIVE_NAME_PARTS = (
    "authorization",
    "cookie",
    "password",
    "passwd",
    "pwd",
    "passphrase",
    "secret",
    "token",
    "apikey",
    "accesskey",
    "authkey",
    "xauth",
    "session",
    "credential",
    "privatekey",
    "csrf",
    "bearer",
    "jwt",
    "inputvalue",
)
SENSITIVE_NAMES = frozenset({"pat", "auth", "sid", "fields", "notefields"})
VALIDATION_INPUT = "input_value="
VALIDATION_TYPE = ", input_type="
QUOTES = "\"'"
OPENING_BRACKETS = "([{"
CLOSING_BRACKETS = ")]}"
LINE_BREAKS = "\r\n"
HEADER_LINE = re.compile(
    r"(?i)(?<![\w-])((?:proxy-)?authorization|(?:set-)?cookie)(\s*+[:=]\s*+)[^\r\n]*+"
)
URL_USERINFO = re.compile(r"://([^\s/?#@:]*+)([:@])")
PERSONAL_ACCESS_TOKEN = re.compile(r"mjc_pat_[A-Za-z0-9_\-]++")
AUTH_SCHEME = re.compile(r"(?<![\w-])((?i:bearer)|Basic|Digest)\s++[^\s\"',;\\]++")
ASSIGNMENT = re.compile(r"(?<![\w-])(\\{0,15}+[\"']|)(\w[\w-]*+)\1(\s*+[:=]\s*+)")
BACKSLASHES = re.compile(r"\\*+")
BARE_VALUE_END = re.compile(r"[\s&;,'\"{}\[\]()]")
WHITESPACE = re.compile(r"\s")
LINE_BREAK = re.compile(r"[\r\n]")
QUOTE_OR_LINE_BREAK = {quote: re.compile(rf"[{quote}\r\n]") for quote in QUOTES}
BRACKET_TOKEN = re.compile(r"[\r\n\"'()\[\]{}]")
JSON_SCALARS = (bool, int, float, type(None))


def _normalized_name(name: str) -> str:
    return name.lower().replace("-", "").replace("_", "")


def is_sensitive(name: str) -> bool:
    normalized = _normalized_name(name)
    return normalized in SENSITIVE_NAMES or any(part in normalized for part in SENSITIVE_NAME_PARTS)


def _line_end(text: str, start: int) -> int:
    match = LINE_BREAK.search(text, start)
    return match.start() if match else len(text)


def _token_end(text: str, start: int) -> int:
    match = WHITESPACE.search(text, start)
    return match.start() if match else len(text)


def _quote_level(backslashes: int) -> int:
    level = 0
    while backslashes % 2 == 1:
        backslashes //= 2
        level += 1
    return level


def _quote_token(quote: str, level: int) -> str:
    return "\\" * ((1 << level) - 1) + quote


def _backslashes_before(text: str, position: int, floor: int) -> int:
    segment = text[floor:position]
    return len(segment) - len(segment.rstrip("\\"))


def _quoted_end(text: str, start: int, quote: str, level: int) -> tuple[int, bool]:
    pattern = QUOTE_OR_LINE_BREAK[quote]
    floor = start
    while (match := pattern.search(text, floor)) is not None:
        position = match.start()
        if text[position] in LINE_BREAKS:
            return position, False
        backslashes = _backslashes_before(text, position, floor)
        found = _quote_level(backslashes)
        if found == level:
            return position + 1, True
        if found < level:
            return position - backslashes, False
        floor = position + 1
    return len(text), False


def _bracket_end(text: str, start: int, level: int) -> int:
    depth = 0
    floor = start
    while (match := BRACKET_TOKEN.search(text, floor)) is not None:
        position = match.start()
        char = text[position]
        if char in LINE_BREAKS:
            return position
        if char in OPENING_BRACKETS:
            depth += 1
        elif char in CLOSING_BRACKETS:
            depth -= 1
            if depth == 0:
                return position + 1
        else:
            backslashes = _backslashes_before(text, position, floor)
            found = _quote_level(backslashes)
            if found < level:
                return position - backslashes
            end, closed = _quoted_end(text, position + 1, char, found)
            if not closed:
                return end
            floor = end
            continue
        floor = position + 1
    return len(text)


def _value_span(text: str, start: int, name_quote: str) -> tuple[int, str]:
    wrapped = f"{name_quote}{REDACTED}{name_quote}"
    backslashes = BACKSLASHES.match(text, start)
    after = backslashes.end() if backslashes else start
    if after < len(text) and text[after] in QUOTES:
        quote = text[after]
        level = _quote_level(after - start)
        end, closed = _quoted_end(text, after + 1, quote, level)
        token = _quote_token(quote, level)
        return end, f"{token}{REDACTED}{token if closed else ''}"
    if text[start] in OPENING_BRACKETS:
        name_level = _quote_level(len(name_quote) - 1) if name_quote else 0
        return _bracket_end(text, start, name_level), wrapped
    bare_end = BARE_VALUE_END.search(text, start + 1)
    return (bare_end.start() if bare_end else len(text)), wrapped


def _mask_assignments(text: str) -> str:
    pieces: list[str] = []
    copied = position = 0
    while (match := ASSIGNMENT.search(text, position)) is not None:
        position = match.end()
        name_quote, name, _ = match.groups()
        if position == len(text) or not is_sensitive(name):
            continue
        end, mask = _value_span(text, position, name_quote)
        pieces += [text[copied:position], mask]
        copied = position = end
    pieces.append(text[copied:])
    return "".join(pieces)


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


def mask_secrets(value: str) -> str:
    value = HEADER_LINE.sub(rf"\g<1>\g<2>{REDACTED}", value)
    value = _mask_validation_inputs(value)
    value = _mask_url_credentials(value)
    value = PERSONAL_ACCESS_TOKEN.sub(REDACTED, value)
    value = AUTH_SCHEME.sub(rf"\g<1> {REDACTED}", value)
    return _mask_assignments(value)


def scrub(value: str) -> str:
    if len(value) <= MAX_SCRUB_CHARS:
        return mask_secrets(value)
    head = value[:MAX_SCRUB_CHARS]
    cut = max(head.rfind(separator) for separator in (" ", "\n", "\t", "\r"))
    return mask_secrets(head[: cut + 1]) + TRUNCATED


def _text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, BaseException):
        return f"{type(value).__name__}: {value}"
    return repr(value)


def redact(value: Any) -> Any:
    if isinstance(value, JSON_SCALARS):
        return value
    if isinstance(value, Mapping):
        return {
            scrub(_text(key)): redact(item)
            for key, item in value.items()
            if not is_sensitive(_text(key))
        }
    if isinstance(value, list | tuple):
        return [redact(item) for item in value]
    if isinstance(value, set | frozenset):
        return sorted(scrub(_text(item)) for item in value)
    return scrub(_text(value))
