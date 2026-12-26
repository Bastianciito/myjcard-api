import unicodedata

from app.domain.card_limits import MAX_SOURCE_CHARS
from app.domain.markup import UNSTORABLE

MAX_NAME_CHARS = 100
MAX_DECK_DEPTH = 10
PATH_SEPARATOR = "::"
LONGEST_RAW_PER_CHAR = 4
NAME_SPACES = (
    " \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


def to_nfc(text: str) -> str:
    if text.isascii():
        return text
    ordered: list[str] = []
    marks: list[str] = []
    for character in text:
        for part in unicodedata.normalize("NFD", character):
            if unicodedata.combining(part):
                marks.append(part)
                continue
            ordered += sorted(marks, key=unicodedata.combining)
            marks.clear()
            ordered.append(part)
    ordered += sorted(marks, key=unicodedata.combining)
    return unicodedata.normalize("NFC", "".join(ordered))


def _storable_nfc(raw: str, limit: int) -> str:
    if len(raw) > limit * LONGEST_RAW_PER_CHAR:
        raise ValueError(f"must be at most {limit} characters")
    if UNSTORABLE.search(raw):
        raise ValueError("must be text without NUL or lone surrogates")
    return to_nfc(raw)


def clean_name(raw: str) -> str:
    name = _storable_nfc(raw, MAX_NAME_CHARS).strip(NAME_SPACES)
    if not 1 <= len(name) <= MAX_NAME_CHARS:
        raise ValueError(f"must be 1 to {MAX_NAME_CHARS} characters")
    if any(unicodedata.category(character) == "Cc" for character in name):
        raise ValueError("must be text without control characters")
    return name


def clean_deck_name(raw: str) -> str:
    name = clean_name(raw)
    if PATH_SEPARATOR in name or name.startswith(":") or name.endswith(":"):
        raise ValueError("a deck name cannot hold '::' or start or end with ':'")
    return name


def split_deck_path(raw: str) -> tuple[str, ...]:
    if len(raw) > MAX_DECK_DEPTH * MAX_NAME_CHARS * LONGEST_RAW_PER_CHAR:
        raise ValueError("no deck has a name of so many characters")
    segments = raw.split(PATH_SEPARATOR)
    if len(segments) > MAX_DECK_DEPTH:
        raise ValueError(f"no deck is deeper than {MAX_DECK_DEPTH} levels")
    return tuple(clean_deck_name(segment) for segment in segments)


def clean_source(raw: str) -> str:
    source = _storable_nfc(raw, MAX_SOURCE_CHARS)
    if len(source) > MAX_SOURCE_CHARS:
        raise ValueError(f"must be at most {MAX_SOURCE_CHARS} characters")
    return source


def check_stylesheet(raw: str) -> str:
    if len(raw) > MAX_SOURCE_CHARS:
        raise ValueError(f"must be at most {MAX_SOURCE_CHARS} characters")
    if UNSTORABLE.search(raw):
        raise ValueError("must be text without NUL or lone surrogates")
    return raw
