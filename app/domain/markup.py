import re
from dataclasses import dataclass, field
from enum import Enum, auto

SLOT_CHARACTER = "\0"
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
ESCAPE = r"\\[*{}\[!:\\-]"
ESCAPED = re.compile(ESCAPE)
LIST_ITEM = re.compile(r"- (?=[^\S\n]*+\S)")
FILLED = r"[^\S\n]*+[^\s{}|]"
READING_TEXT = rf"(?:[^{{}}|\n\0\\]++|{ESCAPE}|\\)++"
MARK = re.compile(
    rf"(?P<escaped>{ESCAPE})"
    r"|(?P<stars>\*++)"
    r"|(?P<newline>\n)"
    rf"|!\[(?P<description>(?:[^\[\]\n\0\\]++|{ESCAPE}|\\)*+)\]\(media:(?P<image>{UUID})\)"
    rf"|\[audio\]\(media:(?P<audio>{UUID})\)"
    rf"|{{(?={FILLED})(?P<base>{READING_TEXT})\|(?={FILLED})(?P<reading>{READING_TEXT})}}"
    r"|\{\{c(?P<cloze>[1-9][0-9]{0,2})::"
    r"|(?P<closing>\}++)"
    r"|(?P<opening>\{)"
    r"|(?P<separator>::)"
    r"|(?P<slot>\0)"
)
UNSTORABLE = re.compile("[\0\ud800-\udfff]")


@dataclass(slots=True)
class Text:
    value: str


@dataclass(slots=True)
class NewLine:
    pass


@dataclass(slots=True)
class ListItem:
    pass


@dataclass(slots=True)
class Slot:
    pass


@dataclass(slots=True)
class Image:
    media_id: str
    description: str


@dataclass(slots=True)
class Audio:
    media_id: str


@dataclass(slots=True)
class Ruby:
    base: str
    reading: str


class Role(Enum):
    TEXT = auto()
    OPEN = auto()
    CLOSE = auto()


@dataclass(slots=True)
class Star:
    size: int
    role: Role = Role.TEXT


@dataclass(slots=True)
class Stars:
    size: int
    can_open: bool
    can_close: bool
    marks: list[Star] = field(default_factory=list)


@dataclass(slots=True)
class ClozeOpen:
    number: int
    closed_at: int = 0
    hint: str | None = None


@dataclass(slots=True)
class ClozeSeparator:
    closed_at: int | None = None


@dataclass(slots=True)
class ClozeClose:
    pass


type Token = (
    Text
    | NewLine
    | ListItem
    | Slot
    | Image
    | Audio
    | Ruby
    | Stars
    | ClozeOpen
    | ClozeSeparator
    | ClozeClose
)


def clean_source(source: str) -> str:
    lines = source.replace("\r\n", "\n").replace("\r", "\n")
    return UNSTORABLE.sub("\N{REPLACEMENT CHARACTER}", lines)


def _unescape(text: str) -> str:
    return ESCAPED.sub(lambda match: match[0][1], text)


@dataclass(slots=True)
class _OpenCloze:
    index: int
    cloze: ClozeOpen
    unclosed_braces: int = 0
    has_text: bool = False
    separator: ClozeSeparator | None = None
    hint_start: int = 0


class _Parser:
    def __init__(self, source: str, *, clozes: bool) -> None:
        self._source = source
        self._clozes = clozes
        self._tokens: list[Token] = []
        self._opened: list[_OpenCloze] = []

    def parse(self) -> list[Token]:
        position = self._skip_list_item(0)
        line_start = 0
        while (match := MARK.search(self._source, position)) is not None:
            self._add_text(self._source[position : match.start()])
            self._add_mark(match)
            position = match.end()
            opens_line = self._clozes and match["cloze"] and match.start() == line_start
            if match["newline"] or opens_line:
                line_start = position
                position = self._skip_list_item(position)
        self._add_text(self._source[position:])
        self._restore_unclosed_clozes()
        _resolve_emphasis(self._tokens)
        return self._tokens

    def _skip_list_item(self, position: int) -> int:
        match = LIST_ITEM.match(self._source, position)
        if match is None:
            return position
        self._tokens.append(ListItem())
        return match.end()

    def _add(self, token: Token) -> None:
        self._tokens.append(token)
        if self._opened:
            self._opened[-1].has_text = True

    def _add_text(self, value: str) -> None:
        if value.strip():
            self._add(Text(value))
        elif value:
            self._tokens.append(Text(value))

    def _add_mark(self, match: re.Match[str]) -> None:
        kind = match.lastgroup
        if kind == "newline":
            self._tokens.append(NewLine())
        elif kind == "escaped":
            self._add(Text(match[0][1]))
        elif kind == "stars":
            self._add(self._stars(match))
        elif kind == "image":
            self._add(Image(match["image"].lower(), _unescape(match["description"])))
        elif kind == "audio":
            self._add(Audio(match["audio"].lower()))
        elif kind == "reading":
            self._add(Ruby(_unescape(match["base"]), _unescape(match["reading"])))
        elif kind == "slot":
            self._add(Slot())
        elif not self._clozes:
            self._add(Text(match[0]))
        else:
            self._add_cloze_mark(match)

    def _stars(self, match: re.Match[str]) -> Stars:
        before = self._source[max(0, match.start() - 1) : match.start()]
        after = self._source[match.end() : match.end() + 1]
        return Stars(
            len(match[0]),
            can_open=bool(after.strip()),
            can_close=bool(before.strip()),
        )

    def _add_cloze_mark(self, match: re.Match[str]) -> None:
        if match["cloze"]:
            cloze = ClozeOpen(int(match["cloze"]))
            self._opened.append(_OpenCloze(len(self._tokens), cloze))
            self._tokens.append(cloze)
        elif match["closing"]:
            self._close_braces(match.start(), len(match[0]))
        elif match["separator"]:
            self._add_separator(match.end())
        else:
            self._add(Text(match[0]))
            if self._opened:
                self._opened[-1].unclosed_braces += 1

    def _add_separator(self, end: int) -> None:
        if not self._opened or not self._opened[-1].has_text:
            self._add(Text("::"))
            return
        separator = ClozeSeparator()
        self._tokens.append(separator)
        self._opened[-1].separator = separator
        self._opened[-1].hint_start = end

    def _close_braces(self, start: int, count: int) -> None:
        end = start + count
        while self._opened and count >= 2 and count > self._opened[-1].unclosed_braces:
            inner = min(self._opened[-1].unclosed_braces, count - 2)
            if inner:
                self._add(Text("}" * inner))
            count -= inner + 2
            opened = self._opened.pop()
            if opened.has_text:
                self._close_cloze(opened, end - count - 2)
            else:
                self._restore(opened)
                self._add(Text("}}"))
        if count:
            self._add(Text("}" * count))
            if self._opened:
                opened = self._opened[-1]
                opened.unclosed_braces = max(0, opened.unclosed_braces - count)

    def _close_cloze(self, opened: _OpenCloze, end: int) -> None:
        closed_at = len(self._tokens)
        opened.cloze.closed_at = closed_at
        if opened.separator is not None:
            hint = self._source[opened.hint_start : end].strip()
            if hint:
                opened.cloze.hint = _unescape(hint.replace("\n", " "))
                opened.separator.closed_at = closed_at
        self._add(ClozeClose())
        if self._opened:
            self._opened[-1].separator = None

    def _restore_unclosed_clozes(self) -> None:
        for opened in self._opened:
            self._restore(opened)

    def _restore(self, opened: _OpenCloze) -> None:
        self._tokens[opened.index] = Text(f"{{{{c{opened.cloze.number}::")
        following = opened.index + 1
        if following < len(self._tokens) and isinstance(self._tokens[following], ListItem):
            self._tokens[following] = Text("- ")


def _close_star(openers: list[Star], size: int) -> Star:
    while (opener := openers.pop()).size != size:
        continue
    opener.role = Role.OPEN
    return Star(size, Role.CLOSE)


def _resolve_stars(stars: Stars, openers: list[Star]) -> None:
    if stars.size > 3:
        stars.marks = [Star(stars.size)]
        return
    remaining = stars.size
    while stars.can_close and remaining:
        sizes = [
            opener.size
            for opener in reversed(openers)
            if opener.size == remaining or (stars.size == 3 and opener.size < remaining)
        ]
        if not sizes:
            break
        stars.marks.append(_close_star(openers, sizes[0]))
        remaining -= sizes[0]
    if not remaining:
        return
    added = [Star(2), Star(1)] if remaining == 3 else [Star(remaining)]
    stars.marks += added
    if stars.can_open:
        sizes = [star.size for star in added]
        openers[:] = [opener for opener in openers if opener.size not in sizes] + added


def _resolve_emphasis(tokens: list[Token]) -> None:
    containers: list[list[Star]] = [[]]
    for token in tokens:
        if isinstance(token, Stars):
            _resolve_stars(token, containers[-1])
        elif isinstance(token, ClozeOpen):
            containers.append([])
        elif isinstance(token, ClozeClose):
            containers.pop()
        elif isinstance(token, NewLine) or (
            isinstance(token, ClozeSeparator) and token.closed_at is not None
        ):
            containers[-1].clear()


def parse_markup(source: str, *, clozes: bool = False) -> list[Token]:
    return _Parser(source, clozes=clozes).parse()
