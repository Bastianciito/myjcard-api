import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from html import escape
from typing import NamedTuple

from app.domain.card_limits import MAX_SIDE_CHARS, CardLimitCode, CardLimitError
from app.domain.markup import (
    Audio,
    ClozeClose,
    ClozeOpen,
    ClozeSeparator,
    Image,
    ListItem,
    NewLine,
    Role,
    Ruby,
    Slot,
    Star,
    Stars,
    Text,
    Token,
)

MEDIA_PATH = "/api/v1/media/"
HIDDEN_TEXT = "..."
EMPHASIS_TAGS = {1: "em", 2: "strong"}
INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf"})


@dataclass(frozen=True)
class CardAudio:
    media_id: str
    hint: int | None = None


@dataclass(frozen=True)
class Fragment:
    html: str = ""
    audio: tuple[CardAudio, ...] = ()
    is_empty: bool = True


class ShownCloze(NamedTuple):
    number: int
    is_revealed: bool


@dataclass
class _Container:
    closing_tag: str = ""
    in_list: bool = False


def _is_visible(text: str) -> bool:
    return any(
        not char.isspace() and unicodedata.category(char) not in INVISIBLE_CATEGORIES
        for char in text
    )


def _star_html(star: Star) -> str:
    if star.role is Role.TEXT:
        return "*" * star.size
    slash = "/" if star.role is Role.CLOSE else ""
    return f"<{slash}{EMPHASIS_TAGS[star.size]}>"


@dataclass
class _HtmlWriter:
    tokens: Sequence[Token]
    slots: Iterator[Fragment]
    shown_cloze: ShownCloze | None
    pieces: list[str] = field(default_factory=list)
    audio: list[CardAudio] = field(default_factory=list)
    containers: list[_Container] = field(default_factory=lambda: [_Container()])
    size: int = 0
    is_empty: bool = True

    def write(self) -> Fragment:
        index = 0
        while index < len(self.tokens):
            index = self._write_token(self.tokens[index], index)
        self._close_container()
        return Fragment("".join(self.pieces), tuple(self.audio), self.is_empty)

    def _grow(self, size: int) -> None:
        self.size += size
        if self.size > MAX_SIDE_CHARS:
            raise CardLimitError(CardLimitCode.CARD_TOO_LARGE)

    def _tag(self, html: str) -> None:
        self._grow(len(html))
        self.pieces.append(html)

    def _text(self, text: str) -> None:
        self._tag(escape(text))
        self.is_empty = self.is_empty and not _is_visible(text)

    def _write_token(self, token: Token, index: int) -> int:
        match token:
            case Text():
                self._text(token.value)
            case Stars():
                self._write_stars(token)
            case NewLine():
                self._write_new_line(index)
            case ListItem():
                self._tag("<li>" if self.containers[-1].in_list else "<ul><li>")
                self.containers[-1].in_list = True
            case Ruby():
                self._tag("<ruby>")
                self._text(token.base)
                self._tag("<rt>")
                self._text(token.reading)
                self._tag("</rt></ruby>")
            case Image():
                description = escape(token.description)
                self._tag(f'<img src="{MEDIA_PATH}{token.media_id}" alt="{description}">')
                self.is_empty = False
            case Audio():
                self._add_audio((CardAudio(token.media_id),))
            case Slot():
                self._write_slot()
            case ClozeOpen():
                return self._open_cloze(token, index)
            case ClozeSeparator():
                if token.closed_at is not None:
                    return token.closed_at
                self._text("::")
            case ClozeClose():
                self._close_container()
        return index + 1

    def _write_stars(self, stars: Stars) -> None:
        for star in stars.marks:
            self._tag(_star_html(star))
            self.is_empty = self.is_empty and star.role is not Role.TEXT

    def _write_new_line(self, index: int) -> None:
        following = self.tokens[index + 1] if index + 1 < len(self.tokens) else None
        if self.containers[-1].in_list:
            self._tag("</li>")
            if not isinstance(following, ListItem):
                self._tag("</ul>")
                self.containers[-1].in_list = False
        elif not isinstance(following, ListItem) or self._is_blank_line(index):
            self._tag("<br>")

    def _is_blank_line(self, end: int) -> bool:
        return end == 0 or isinstance(self.tokens[end - 1], NewLine | ClozeOpen)

    def _open_cloze(self, cloze: ClozeOpen, index: int) -> int:
        if self.shown_cloze is None or cloze.number != self.shown_cloze.number:
            self.containers.append(_Container())
            return index + 1
        self._tag('<span class="cloze">')
        self.containers.append(_Container(closing_tag="</span>"))
        if self.shown_cloze.is_revealed:
            return index + 1
        self._text(f"[{cloze.hint or HIDDEN_TEXT}]")
        return cloze.closed_at

    def _close_container(self) -> None:
        container = self.containers.pop()
        self._tag(("</li></ul>" if container.in_list else "") + container.closing_tag)

    def _add_audio(self, audio: tuple[CardAudio, ...]) -> None:
        self._grow(sum(len(item.media_id) for item in audio))
        self.audio += audio
        self.is_empty = self.is_empty and not audio

    def _write_slot(self) -> None:
        slot = next(self.slots)
        self._tag(slot.html)
        self._add_audio(slot.audio)
        self.is_empty = self.is_empty and slot.is_empty


def write_html(
    tokens: Sequence[Token],
    *,
    slots: Iterable[Fragment] = (),
    shown_cloze: ShownCloze | None = None,
) -> Fragment:
    return _HtmlWriter(tokens, iter(slots), shown_cloze).write()
