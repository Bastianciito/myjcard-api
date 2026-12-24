import unicodedata
from collections.abc import Sequence

from app.domain.markup import (
    Audio,
    ClozeClose,
    ClozeOpen,
    ClozeSeparator,
    Image,
    NewLine,
    Role,
    Ruby,
    Stars,
    Text,
    Token,
    clean_source,
    parse_markup,
)


def cloze_numbers(tokens: Sequence[Token]) -> frozenset[int]:
    return frozenset(token.number for token in tokens if isinstance(token, ClozeOpen))


def _unmarked(token: Token) -> str:
    match token:
        case Text():
            return token.value
        case Stars():
            return "".join("*" * star.size for star in token.marks if star.role is Role.TEXT)
        case Ruby():
            return token.base
        case NewLine():
            return " "
        case ClozeSeparator():
            return "::"
        case _:
            return ""


def _plain(token: Token) -> str:
    return token.description if isinstance(token, Image) else _unmarked(token)


def _comparable(token: Token) -> str:
    match token:
        case Image() | Audio():
            return f"media:{token.media_id}"
        case ClozeOpen():
            return f"{{{{c{token.number}::"
        case ClozeClose():
            return "}}"
        case _:
            return _unmarked(token)


def _without_hints(tokens: Sequence[Token]) -> list[Token]:
    shown: list[Token] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if isinstance(token, ClozeSeparator) and token.closed_at is not None:
            index = token.closed_at
            continue
        shown.append(token)
        index += 1
    return shown


def plain_text(tokens: Sequence[Token]) -> str:
    return "".join(_plain(token) for token in _without_hints(tokens))


def text_for_checksum(source: str) -> str:
    tokens = parse_markup(clean_source(source), clozes=True)
    text = "".join(_comparable(token) for token in _without_hints(tokens))
    return unicodedata.normalize("NFC", text).strip()
