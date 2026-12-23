import json
import re
from collections.abc import Callable
from typing import cast

from app.infra.observability.sensitive_names import REDACTED, is_sensitive

DOCUMENT_STARTS = ("{", "[", '"')
STRING = re.compile(r'"(?:[^"\\]++|\\.)*+"')
STRING_OR_BRACKET = re.compile(r'"(?:[^"\\]++|\\.)*+"|[\[\]{}]')
KEY_SEPARATOR = re.compile(r"\s*+:\s*+")
SCALAR = re.compile(r"[^\s,\]}]++")


def is_json_document(text: str) -> bool:
    if not text.lstrip()[:1].startswith(DOCUMENT_STARTS):
        return False
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def _value_end(text: str, start: int) -> int:
    if text[start] not in "[{":
        value = STRING.match(text, start) or SCALAR.match(text, start)
        return value.end() if value else start
    depth = 0
    for token in STRING_OR_BRACKET.finditer(text, start):
        if token.group() in ("[", "{"):
            depth += 1
        elif token.group() in ("]", "}"):
            depth -= 1
        if depth == 0:
            return token.end()
    return len(text)


def mask_json_document(text: str, mask_text: Callable[[str], str]) -> str:
    pieces: list[str] = []
    copied = position = 0
    while (literal := STRING.search(text, position)) is not None:
        position = literal.end()
        content = cast("str", json.loads(literal.group()))
        separator = KEY_SEPARATOR.match(text, position)
        if separator is not None and is_sensitive(content):
            position = _value_end(text, separator.end())
            pieces += [text[copied : separator.end()], f'"{REDACTED}"']
            copied = position
            continue
        masked = mask_text(content)
        if masked != content:
            pieces += [text[copied : literal.start()], json.dumps(masked)]
            copied = position
    pieces.append(text[copied:])
    return "".join(pieces)
