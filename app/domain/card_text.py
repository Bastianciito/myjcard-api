import unicodedata
from collections.abc import Sequence

from app.domain.markup import ClozeSeparator, Image, NewLine, Role, Ruby, Stars, Text, Token


def _unmarked(token: Token) -> str:
    match token:
        case Text(value=text) | Ruby(base=text) | Image(description=text):
            return text
        case Stars():
            return "".join("*" * star.size for star in token.marks if star.role is Role.TEXT)
        case NewLine():
            return " "
        case ClozeSeparator():
            return "::"
        case _:
            return ""


def plain_text(tokens: Sequence[Token]) -> str:
    pieces: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if isinstance(token, ClozeSeparator) and token.closed_at is not None:
            index = token.closed_at
            continue
        pieces.append(_unmarked(token))
        index += 1
    return "".join(pieces)


def text_for_checksum(source: str) -> str:
    return unicodedata.normalize("NFC", source).strip()
