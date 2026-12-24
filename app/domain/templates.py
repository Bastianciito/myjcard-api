import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, StrEnum
from html import escape
from typing import Self

from app.domain.cloze import cloze_numbers, render_cloze
from app.domain.sanitize import (
    MAX_HTML_CHARS,
    HtmlLimitError,
    has_content,
    plain_text,
    sanitize_and_extract_audio,
    sanitize_html,
)

FRONT_SIDE = "FrontSide"
FIELD_NAME = re.compile(r"[^\s{}:#^/!&>=](?:[^{}:]*[^\s{}:])?")


class TemplateErrorCode(StrEnum):
    TOO_LARGE = "template_too_large"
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


def _check_sections(parts: tuple[str | Tag, ...]) -> None:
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


def _parse(source: str) -> tuple[str | Tag, ...]:
    if len(source) > MAX_HTML_CHARS:
        raise TemplateError(TemplateErrorCode.TOO_LARGE, MAX_HTML_CHARS)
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
    front: tuple[str | Tag, ...]
    back: tuple[str | Tag, ...]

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
    audio_front: tuple[str, ...]
    audio_back: tuple[str, ...]

    @property
    def exists(self) -> bool:
        return bool(self.audio_front) or has_content(self.front)


class _Fields:
    def __init__(self, values: Mapping[str, str], cloze_number: int | None) -> None:
        self._values = values
        self._cloze_number = cloze_number
        self._sanitized: dict[str, str] = {}
        self._filled: dict[str, bool] = {}
        self._rendered: dict[tuple[Operation, str, bool], str] = {}

    def html(self, tag: Tag) -> str:
        if tag.field not in self._values:
            raise TemplateError(TemplateErrorCode.UNKNOWN_FIELD, tag.position)
        if tag.field not in self._sanitized:
            self._sanitized[tag.field] = sanitize_html(self._values[tag.field])
        return self._sanitized[tag.field]

    def is_filled(self, tag: Tag) -> bool:
        html = self.html(tag)
        if tag.field not in self._filled:
            self._filled[tag.field] = has_content(html)
        return self._filled[tag.field]

    def rendered(self, tag: Tag, *, revealed: bool) -> str:
        key = (tag.operation, tag.field, revealed)
        if key not in self._rendered:
            self._rendered[key] = self._render(tag, revealed=revealed)
        return self._rendered[key]

    def _render(self, tag: Tag, *, revealed: bool) -> str:
        html = self.html(tag)
        if tag.operation is Operation.TEXT:
            return escape(plain_text(html))
        if tag.operation is Operation.CLOZE:
            if self._cloze_number is None:
                return ""
            return render_cloze(html, self._cloze_number, revealed=revealed)
        if tag.operation is Operation.HINT:
            if not self.is_filled(tag):
                return ""
            label = escape(tag.field)
            return f'<details class="hint"><summary>{label}</summary>{html}</details>'
        return html


def _render_side(parts: tuple[str | Tag, ...], fields: _Fields, front: str | None) -> str:
    pieces: list[str] = []
    size = 0
    shown = [True]
    for part in parts:
        if isinstance(part, Tag) and part.operation is Operation.END:
            shown.pop()
            continue
        if isinstance(part, Tag) and part.operation in {Operation.IF_FILLED, Operation.IF_EMPTY}:
            expected = part.operation is Operation.IF_FILLED
            shown.append(fields.is_filled(part) is expected and shown[-1])
            continue
        if isinstance(part, str):
            piece = part
        elif part.operation is Operation.FRONT_SIDE:
            piece = front or ""
        else:
            piece = fields.rendered(part, revealed=front is not None)
        if shown[-1]:
            size += len(piece)
            if size > MAX_HTML_CHARS:
                raise HtmlLimitError
            pieces.append(piece)
    return "".join(pieces)


def render_card(
    template: CardTemplate, fields: Mapping[str, str], cloze_number: int | None = None
) -> RenderedCard:
    values = _Fields(fields, cloze_number)
    front, audio_front = sanitize_and_extract_audio(_render_side(template.front, values, None))
    back, audio_back = sanitize_and_extract_audio(_render_side(template.back, values, front))
    return RenderedCard(front, back, audio_front, audio_back)


def cloze_card_numbers(template: CardTemplate, fields: Mapping[str, str]) -> tuple[int, ...]:
    values = _Fields(fields, None)
    numbers = {
        number
        for part in template.front
        if isinstance(part, Tag) and part.operation is Operation.CLOZE
        for number in cloze_numbers(values.html(part))
    }
    return tuple(sorted(numbers))
