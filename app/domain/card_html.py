import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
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
CLOZE_TAG = '<span class="cloze">'
CLOZE_END_TAG = "</span>"
EMPHASIS_TAGS = {1: "em", 2: "strong"}
INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf"})


@dataclass(frozen=True)
class CardAudio:
    media_id: str
    hint: int | None = None


@dataclass(frozen=True)
class HintAudio:
    number: int
    sounds: tuple["Sound", ...]


type Sound = CardAudio | HintAudio


def flatten(sounds: Iterable[Sound], hint: int | None = None) -> Iterator[CardAudio]:
    for sound in sounds:
        if isinstance(sound, HintAudio):
            yield from flatten(sound.sounds, sound.number)
        elif hint is None:
            yield sound
        else:
            yield replace(sound, hint=hint)


def _size_of(sound: Sound) -> int:
    if isinstance(sound, HintAudio):
        return sum(map(_size_of, sound.sounds))
    return len(sound.media_id)


@dataclass(frozen=True)
class Fragment:
    html: str = ""
    audio: tuple[Sound, ...] = ()
    is_empty: bool = True


class TextPosition(NamedTuple):
    token: int
    html: int
    audio: int


@dataclass(frozen=True)
class ClozeSpan:
    hint: str | None
    start: TextPosition
    end: TextPosition


@dataclass(frozen=True)
class ClozeField:
    text: Fragment
    spans: Mapping[int, Sequence[ClozeSpan]]

    def show(self, number: int, *, is_revealed: bool) -> Fragment:
        spans = self.spans.get(number)
        if spans is None:
            return Fragment()
        return self._revealed(spans) if is_revealed else self._hidden(spans)

    def _hidden(self, spans: Sequence[ClozeSpan]) -> Fragment:
        pieces: list[str] = []
        audio: list[Sound] = []
        shown = TextPosition(token=-1, html=0, audio=0)
        for span in spans:
            if span.start.token < shown.token:
                continue
            pieces.append(self.text.html[shown.html : span.start.html])
            pieces.append(f"{CLOZE_TAG}[{escape(span.hint or HIDDEN_TEXT)}]{CLOZE_END_TAG}")
            audio += self.text.audio[shown.audio : span.start.audio]
            shown = span.end
        pieces.append(self.text.html[shown.html :])
        audio += self.text.audio[shown.audio :]
        return Fragment("".join(pieces), tuple(audio), is_empty=False)

    def _revealed(self, spans: Sequence[ClozeSpan]) -> Fragment:
        tags = [(span.start, CLOZE_TAG) for span in spans]
        tags += [(span.end, CLOZE_END_TAG) for span in spans]
        pieces: list[str] = []
        copied = 0
        for position, tag in sorted(tags):
            pieces += [self.text.html[copied : position.html], tag]
            copied = position.html
        pieces.append(self.text.html[copied:])
        return replace(self.text, html="".join(pieces))


@dataclass
class _Container:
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
    pieces: list[str] = field(default_factory=list)
    audio: list[Sound] = field(default_factory=list)
    containers: list[_Container] = field(default_factory=lambda: [_Container()])
    opened: list[tuple[ClozeOpen, TextPosition]] = field(default_factory=list)
    clozes: list[tuple[int, ClozeSpan]] = field(default_factory=list)
    html_size: int = 0
    audio_size: int = 0
    is_empty: bool = True

    def write(self) -> Fragment:
        index = 0
        while index < len(self.tokens):
            index = self._write_token(self.tokens[index], index)
        self._close_container()
        return Fragment("".join(self.pieces), tuple(self.audio), self.is_empty)

    def _check_size(self) -> None:
        if self.html_size + self.audio_size > MAX_SIDE_CHARS:
            raise CardLimitError(CardLimitCode.CARD_TOO_LARGE)

    def _tag(self, html: str) -> None:
        self.html_size += len(html)
        self._check_size()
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
                self.opened.append((token, self._position(index)))
                self.containers.append(_Container())
            case ClozeSeparator():
                if token.closed_at is not None:
                    return token.closed_at
                self._text("::")
            case ClozeClose():
                self._close_container()
                cloze, start = self.opened.pop()
                span = ClozeSpan(cloze.hint, start, self._position(index))
                self.clozes.append((cloze.number, span))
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

    def _position(self, index: int) -> TextPosition:
        return TextPosition(index, self.html_size, len(self.audio))

    def _close_container(self) -> None:
        if self.containers.pop().in_list:
            self._tag("</li></ul>")

    def _add_audio(self, audio: tuple[Sound, ...]) -> None:
        self.audio_size += sum(map(_size_of, audio))
        self._check_size()
        self.audio += audio
        self.is_empty = self.is_empty and not audio

    def _write_slot(self) -> None:
        slot = next(self.slots)
        self._tag(slot.html)
        self._add_audio(slot.audio)
        self.is_empty = self.is_empty and slot.is_empty


def write_html(tokens: Sequence[Token], *, slots: Iterable[Fragment] = ()) -> Fragment:
    return _HtmlWriter(tokens, iter(slots)).write()


def write_cloze_field(tokens: Sequence[Token]) -> ClozeField:
    writer = _HtmlWriter(tokens, iter(()))
    text = writer.write()
    spans: dict[int, list[ClozeSpan]] = {}
    for number, span in sorted(writer.clozes, key=lambda cloze: cloze[1].start):
        spans.setdefault(number, []).append(span)
    return ClozeField(text, spans)
