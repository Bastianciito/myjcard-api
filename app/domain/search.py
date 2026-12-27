import re
from dataclasses import dataclass
from enum import StrEnum

from app.domain.markup import UNSTORABLE
from app.domain.note_tags import clean_tag
from app.domain.text_rules import clean_name, split_deck_path, to_nfc

MAX_QUERY_CHARS = 500
MAX_CONDITIONS = 20
QUOTE = '"'
NEGATION = "-"
OPERATOR = re.compile(r"(deck|tag|note|is|has|prop):", re.IGNORECASE)
LAPSES = re.compile(r"lapses(>=|<=|!=|>|<|=)([0-9]{1,9})", re.IGNORECASE)


class StudyState(StrEnum):
    NEW = "new"
    DUE = "due"
    SUSPENDED = "suspended"


class MediaKind(StrEnum):
    IMAGE = "image"
    AUDIO = "audio"


class Comparison(StrEnum):
    MORE = ">"
    AT_LEAST = ">="
    LESS = "<"
    AT_MOST = "<="
    EQUAL = "="
    DIFFERENT = "!="


@dataclass(frozen=True, slots=True)
class TextContains:
    text: str


@dataclass(frozen=True, slots=True)
class InDeck:
    path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Tagged:
    tag: str


@dataclass(frozen=True, slots=True)
class OfNoteType:
    name: str


@dataclass(frozen=True, slots=True)
class IsInState:
    state: StudyState


@dataclass(frozen=True, slots=True)
class HasMedia:
    kind: MediaKind


@dataclass(frozen=True, slots=True)
class LapsesAre:
    comparison: Comparison
    count: int


type Term = TextContains | InDeck | Tagged | OfNoteType | IsInState | HasMedia | LapsesAre


@dataclass(frozen=True, slots=True)
class Condition:
    term: Term
    negated: bool


class SearchError(ValueError):
    def __init__(self, position: int) -> None:
        super().__init__(f"error at character {position}")
        self.position = position


@dataclass(frozen=True, slots=True)
class _Word:
    start: int
    text: str
    positions: tuple[int, ...]
    unquoted: int
    end: int


def _read_word(source: str, start: int) -> _Word:
    text: list[str] = []
    positions: list[int] = []
    opened: int | None = None
    unquoted: int | None = None
    index = start
    while index < len(source) and (opened is not None or not source[index].isspace()):
        if source[index] == QUOTE:
            opened = index if opened is None else None
            unquoted = len(text) if unquoted is None else unquoted
        else:
            text.append(source[index])
            positions.append(index)
        index += 1
    if opened is not None:
        raise SearchError(opened)
    value = "".join(text)
    return _Word(
        start, value, tuple(positions), len(value) if unquoted is None else unquoted, index
    )


def _words(source: str) -> list[_Word]:
    words: list[_Word] = []
    index = 0
    while index < len(source):
        if source[index].isspace():
            index += 1
            continue
        words.append(_read_word(source, index))
        index = words[-1].end
    return words


def _term(operator: str, value: str) -> Term:
    match operator:
        case "deck":
            return InDeck(split_deck_path(value))
        case "tag":
            return Tagged(clean_tag(value))
        case "note":
            return OfNoteType(clean_name(value))
        case "is":
            return IsInState(StudyState(value.lower()))
        case "has":
            return HasMedia(MediaKind(value.lower()))
        case _:
            found = LAPSES.fullmatch(value)
            if found is None:
                raise ValueError("unknown property")
            return LapsesAre(Comparison(found[1]), int(found[2]))


def _condition(word: _Word) -> Condition:
    negated = word.text.startswith(NEGATION) and word.unquoted > 0
    skipped = 1 if negated else 0
    text = word.text[skipped:]
    operator = OPERATOR.match(text)
    if operator is None or skipped + operator.end() > word.unquoted:
        if not text:
            raise SearchError(word.start)
        return Condition(TextContains(to_nfc(text)), negated=negated)
    value_start = skipped + operator.end()
    value = text[operator.end() :]
    position = word.positions[value_start - 1] + 1
    if not value:
        raise SearchError(position)
    try:
        return Condition(_term(operator[1].lower(), value), negated=negated)
    except ValueError:
        raise SearchError(position) from None


def parse_query(source: str) -> tuple[Condition, ...]:
    if len(source) > MAX_QUERY_CHARS:
        raise SearchError(MAX_QUERY_CHARS)
    unstorable = UNSTORABLE.search(source)
    if unstorable is not None:
        raise SearchError(unstorable.start())
    conditions: dict[Condition, None] = {}
    for word in _words(source):
        condition = _condition(word)
        if condition not in conditions and len(conditions) == MAX_CONDITIONS:
            raise SearchError(word.start)
        conditions[condition] = None
    return tuple(conditions)
