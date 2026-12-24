import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from enum import Enum, StrEnum
from html import escape
from itertools import count
from typing import Self

from app.domain.card_html import CardAudio, Fragment, ShownCloze, write_html
from app.domain.card_limits import check_fields, check_template_source
from app.domain.card_text import cloze_numbers, plain_text
from app.domain.markup import SLOT_CHARACTER, Text, Token, clean_source, parse_markup

FRONT_SIDE = "FrontSide"
FIELD_NAME = re.compile(r"[^\s{}:#^/!&>=](?:[^{}:]*[^\s{}:])?")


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
    while (start := source.find("{{", position)) != -1:
        end = source.find("}}", start + 2)
        if end == -1:
            raise TemplateError(TemplateErrorCode.UNCLOSED_TAG, start)
        parts += [source[position:start], _parse_tag(source[start + 2 : end], start)]
        position = end + 2
    parts.append(source[position:])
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
    audio_front: tuple[CardAudio, ...]
    audio_back: tuple[CardAudio, ...]
    exists: bool


class _Fields:
    def __init__(self, values: Mapping[str, str], cloze_number: int | None) -> None:
        check_fields(values)
        self._values = values
        self._cloze_number = cloze_number
        self._hint_numbers = count(1)
        self._cloze_tokens: dict[str, list[Token]] = {}
        self._fragments: dict[tuple[Operation, str, bool], Fragment] = {}

    def source(self, tag: Tag) -> str:
        if tag.field not in self._values:
            raise TemplateError(TemplateErrorCode.UNKNOWN_FIELD, tag.position)
        return self._values[tag.field]

    def cloze_tokens(self, tag: Tag) -> list[Token]:
        if tag.field not in self._cloze_tokens:
            source = clean_source(self.source(tag))
            self._cloze_tokens[tag.field] = parse_markup(source, clozes=True)
        return self._cloze_tokens[tag.field]

    def is_filled(self, tag: Tag) -> bool:
        return not self._fragment(Operation.HTML, tag, is_back=False).is_empty

    def fragment(self, tag: Tag, *, is_back: bool) -> Fragment:
        if tag.operation is Operation.HINT:
            return self._hint(tag)
        return self._fragment(tag.operation, tag, is_back=is_back)

    def _hint(self, tag: Tag) -> Fragment:
        content = self._fragment(Operation.HTML, tag, is_back=False)
        if content.is_empty:
            return Fragment()
        number = next(self._hint_numbers)
        return Fragment(
            f'<details class="hint" data-hint="{number}"><summary>{escape(tag.field)}</summary>'
            f"{content.html}</details>",
            tuple(replace(audio, hint=number) for audio in content.audio),
            is_empty=False,
        )

    def _fragment(self, operation: Operation, tag: Tag, *, is_back: bool) -> Fragment:
        key = (operation, tag.field, is_back and operation is Operation.CLOZE)
        if key not in self._fragments:
            self._fragments[key] = self._render(operation, tag, is_back=is_back)
        return self._fragments[key]

    def _render(self, operation: Operation, tag: Tag, *, is_back: bool) -> Fragment:
        if operation is Operation.TEXT:
            return write_html([Text(plain_text(self.cloze_tokens(tag)))])
        if operation is Operation.HTML:
            return write_html(parse_markup(clean_source(self.source(tag))))
        tokens = self.cloze_tokens(tag)
        if self._cloze_number is None or self._cloze_number not in cloze_numbers(tokens):
            return Fragment()
        return write_html(
            tokens,
            shown_cloze=ShownCloze(self._cloze_number, is_revealed=is_back),
        )


def _shown_parts(parts: TemplateParts, fields: _Fields) -> Iterator[str | Tag]:
    shown = [True]
    for part in parts:
        if isinstance(part, str) or part.operation is Operation.FRONT_SIDE:
            if shown[-1]:
                yield part
        elif part.operation is Operation.END:
            shown.pop()
        elif part.operation in {Operation.IF_FILLED, Operation.IF_EMPTY}:
            expected = part.operation is Operation.IF_FILLED
            shown.append(fields.is_filled(part) is expected and shown[-1])
        else:
            fields.source(part)
            if shown[-1]:
                yield part


def _render_side(parts: TemplateParts, fields: _Fields, front: Fragment | None) -> Fragment:
    shown = list(_shown_parts(parts, fields))
    source = "".join(
        clean_source(part) if isinstance(part, str) else SLOT_CHARACTER for part in shown
    )
    slots = (
        front
        if front is not None and part.operation is Operation.FRONT_SIDE
        else fields.fragment(part, is_back=front is not None)
        for part in shown
        if isinstance(part, Tag)
    )
    return write_html(parse_markup(source), slots=slots)


def render_card(
    template: CardTemplate, fields: Mapping[str, str], cloze_number: int | None = None
) -> RenderedCard:
    values = _Fields(fields, cloze_number)
    front = _render_side(template.front, values, None)
    back = _render_side(template.back, values, replace(front, audio=()))
    return RenderedCard(front.html, back.html, front.audio, back.audio, not front.is_empty)


def cloze_card_numbers(template: CardTemplate, fields: Mapping[str, str]) -> tuple[int, ...]:
    values = _Fields(fields, None)
    clozes = {
        part.field: values.cloze_tokens(part)
        for part in template.front
        if isinstance(part, Tag) and part.operation is Operation.CLOZE
    }
    numbers = {number for tokens in clozes.values() for number in cloze_numbers(tokens)}
    return tuple(sorted(numbers))
