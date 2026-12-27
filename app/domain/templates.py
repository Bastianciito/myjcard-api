import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from enum import Enum, StrEnum
from html import escape
from itertools import count
from typing import Self

from app.domain.card_html import (
    CardAudio,
    ClozeField,
    Fragment,
    HintAudio,
    Sound,
    flatten,
    write_cloze_field,
    write_html,
)
from app.domain.card_limits import check_fields, check_template_source
from app.domain.card_text import plain_text
from app.domain.markup import ESCAPE, SLOT_CHARACTER, Text, clean_source, parse_markup

FRONT_SIDE = "FrontSide"
FIELD_NAME = re.compile(r"[^\s{}:#^/!&>=](?:[^{}:]*[^\s{}:])?")

TAG_START = "{{"
TAG_START_OR_ESCAPE = re.compile(rf"{ESCAPE}|{re.escape(TAG_START)}")


class TemplateErrorCode(StrEnum):
    UNCLOSED_TAG = "template_unclosed_tag"
    INVALID_TAG = "template_invalid_tag"
    UNBALANCED_SECTION = "template_unbalanced_section"
    FRONT_SIDE_ON_FRONT = "template_front_side_on_front"
    UNKNOWN_FIELD = "template_unknown_field"


class TemplateError(ValueError):
    def __init__(self, code: TemplateErrorCode, position: int) -> None:
        super().__init__(f"{code} at position {position}")
        self.code = code
        self.position = position


class Operation(Enum):
    HTML = "html"
    CLOZE = "cloze"
    TEXT = "text"
    HINT = "hint"
    FRONT_SIDE = "front side"
    IF_FILLED = "#"
    IF_EMPTY = "^"
    END = "/"


FILTERS = {
    operation.value: operation for operation in (Operation.CLOZE, Operation.TEXT, Operation.HINT)
}
SECTIONS = {
    operation.value: operation
    for operation in (Operation.IF_FILLED, Operation.IF_EMPTY, Operation.END)
}


@dataclass(frozen=True)
class Tag:
    operation: Operation
    field: str
    position: int


def is_valid_field_name(name: str) -> bool:
    return name != FRONT_SIDE and FIELD_NAME.fullmatch(name) is not None


def _parse_tag(content: str, position: int) -> Tag:
    body = content.strip()
    if body == FRONT_SIDE:
        return Tag(Operation.FRONT_SIDE, "", position)
    operation = SECTIONS.get(body[:1])
    if operation is not None:
        name = body[1:].strip()
    else:
        prefix, colon, rest = body.partition(":")
        operation = FILTERS.get(prefix) if colon else Operation.HTML
        name = rest.strip() if colon else body
    if operation is None or not is_valid_field_name(name):
        raise TemplateError(TemplateErrorCode.INVALID_TAG, position)
    return Tag(operation, name, position)


type TemplateParts = tuple[str | Tag, ...]


def _check_sections(parts: TemplateParts) -> None:
    opened: list[Tag] = []
    for part in parts:
        if isinstance(part, str):
            continue
        if part.operation in {Operation.IF_FILLED, Operation.IF_EMPTY}:
            opened.append(part)
        elif part.operation is Operation.END and (not opened or opened.pop().field != part.field):
            raise TemplateError(TemplateErrorCode.UNBALANCED_SECTION, part.position)
    if opened:
        raise TemplateError(TemplateErrorCode.UNBALANCED_SECTION, opened[-1].position)


def _parse(source: str) -> TemplateParts:
    check_template_source(source)
    parts: list[str | Tag] = []
    position = 0
    copied = 0
    while (match := TAG_START_OR_ESCAPE.search(source, position)) is not None:
        start, position = match.span()
        if match[0] != TAG_START:
            continue
        end = source.find("}}", position)
        if end == -1:
            raise TemplateError(TemplateErrorCode.UNCLOSED_TAG, start)
        parts += [source[copied:start], _parse_tag(source[position:end], start)]
        copied = position = end + 2
    parts.append(source[copied:])
    parsed = tuple(parts)
    _check_sections(parsed)
    return parsed


@dataclass(frozen=True)
class CardTemplate:
    front: TemplateParts
    back: TemplateParts

    @classmethod
    def parse(cls, front: str, back: str) -> Self:
        template = cls(_parse(front), _parse(back))
        for part in template.front:
            if isinstance(part, Tag) and part.operation is Operation.FRONT_SIDE:
                raise TemplateError(TemplateErrorCode.FRONT_SIDE_ON_FRONT, part.position)
        return template


@dataclass(frozen=True)
class RenderedCard:
    front: str
    back: str
    front_sounds: tuple[Sound, ...]
    back_sounds: tuple[Sound, ...]
    exists: bool

    @property
    def audio_front(self) -> tuple[CardAudio, ...]:
        return tuple(flatten(self.front_sounds))

    @property
    def audio_back(self) -> tuple[CardAudio, ...]:
        return tuple(flatten(self.back_sounds))


class NoteFields:
    def __init__(self, values: Mapping[str, str]) -> None:
        check_fields(values)
        self._values = values
        self._clozes: dict[str, ClozeField] = {}
        self._fragments: dict[tuple[Operation, str], Fragment] = {}

    def __contains__(self, name: str) -> bool:
        return name in self._values

    def is_filled(self, name: str) -> bool:
        return not self.fragment(Operation.HTML, name).is_empty

    def fragment(self, operation: Operation, name: str) -> Fragment:
        key = (operation, name)
        if key not in self._fragments:
            is_text = operation is Operation.TEXT
            tokens = parse_markup(clean_source(self._values[name]), clozes=is_text)
            self._fragments[key] = write_html([Text(plain_text(tokens))] if is_text else tokens)
        return self._fragments[key]

    def cloze(self, name: str) -> ClozeField:
        if name not in self._clozes:
            tokens = parse_markup(clean_source(self._values[name]), clozes=True)
            self._clozes[name] = write_cloze_field(tokens)
        return self._clozes[name]


def _shown_parts(parts: TemplateParts, fields: NoteFields) -> Iterator[str | Tag]:
    shown = [True]
    for part in parts:
        if isinstance(part, str) or part.operation is Operation.FRONT_SIDE:
            if shown[-1]:
                yield part
        elif part.operation is Operation.END:
            shown.pop()
        elif part.field not in fields:
            raise TemplateError(TemplateErrorCode.UNKNOWN_FIELD, part.position)
        elif part.operation in {Operation.IF_FILLED, Operation.IF_EMPTY}:
            expected = part.operation is Operation.IF_FILLED
            shown.append(fields.is_filled(part.field) is expected and shown[-1])
        elif shown[-1]:
            yield part


class _Side:
    def __init__(self, parts: TemplateParts, fields: NoteFields) -> None:
        shown = list(_shown_parts(parts, fields))
        source = "".join(
            clean_source(part) if isinstance(part, str) else SLOT_CHARACTER for part in shown
        )
        self.tokens = parse_markup(source)
        self.tags = [part for part in shown if isinstance(part, Tag)]


class _CardWriter:
    def __init__(self, fields: NoteFields, cloze_number: int | None) -> None:
        self._fields = fields
        self._cloze_number = cloze_number
        self._hint_numbers = count(1)

    def write(self, side: _Side, front: Fragment | None = None) -> Fragment:
        clozes: dict[str, Fragment] = {}
        slots = (self._slot(tag, front, clozes) for tag in side.tags)
        return write_html(side.tokens, slots=slots)

    def _slot(self, tag: Tag, front: Fragment | None, clozes: dict[str, Fragment]) -> Fragment:
        match tag.operation:
            case Operation.FRONT_SIDE:
                return front or Fragment()
            case Operation.HINT:
                return self._hint(tag.field)
            case Operation.CLOZE:
                if tag.field not in clozes:
                    clozes[tag.field] = self._cloze(tag.field, is_revealed=front is not None)
                return clozes[tag.field]
            case _:
                return self._fields.fragment(tag.operation, tag.field)

    def _cloze(self, name: str, *, is_revealed: bool) -> Fragment:
        if self._cloze_number is None:
            return Fragment()
        return self._fields.cloze(name).show(self._cloze_number, is_revealed=is_revealed)

    def _hint(self, name: str) -> Fragment:
        content = self._fields.fragment(Operation.HTML, name)
        if content.is_empty:
            return Fragment()
        number = next(self._hint_numbers)
        return Fragment(
            f'<details class="hint" data-hint="{number}"><summary>{escape(name)}</summary>'
            f"{content.html}</details>",
            (HintAudio(number, content.audio),) if content.audio else (),
            is_empty=False,
        )


class NoteCards:
    def __init__(self, template: CardTemplate, fields: NoteFields) -> None:
        self._fields = fields
        self._front = _Side(template.front, fields)
        self._back = _Side(template.back, fields)

    def cloze_numbers(self) -> tuple[int, ...]:
        names = {tag.field for tag in self._front.tags if tag.operation is Operation.CLOZE}
        return tuple(
            sorted({number for name in names for number in self._fields.cloze(name).spans})
        )

    def render(self, cloze_number: int | None = None) -> RenderedCard:
        writer = _CardWriter(self._fields, cloze_number)
        front = writer.write(self._front)
        back = writer.write(self._back, replace(front, audio=()))
        return RenderedCard(front.html, back.html, front.audio, back.audio, not front.is_empty)
