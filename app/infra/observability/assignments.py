import re
from bisect import bisect_left
from dataclasses import dataclass
from enum import Enum, auto
from functools import cached_property

from app.infra.observability.sensitive_names import REDACTED, is_sensitive

MIN_BRACKET_BUDGET = 1_000
QUOTES = "\"'"
OPENING_BRACKETS = "([{"
CLOSING_BRACKETS = ")]}"
ASSIGNMENT = re.compile(
    r"(?:(?<!\\)(?P<quote>\\*+[\"'])(?P<quoted>[^\"'\\:=\r\n]++)(?P=quote)"
    r"|(?<![\w.-])[-.]*+(?:(?<![:=])(?P<first>\w[\w.-]*+)[ \t])?(?P<last>\w[\w.-]*+))"
    r"\s*+[:=]\s*+"
)
AUTH_SCHEME_PREFIX = re.compile(r"(?:(?i:bearer|basic|digest)[ \t]++)++(?=\S)")
LITERAL_PREFIX = re.compile(r"(?i:br|rb|fr|rf|u8|[bfru])(?=\\*+[\"'])")
QUOTE_AFTER_BACKSLASHES = re.compile(r"\\*+[\"']")
MARKER_END = re.compile(r"[,;]?+(?:\s|$)")
ADJACENT_LITERAL = re.compile(r"(?:\s|\\++n)++(?i:[bru])?(?P<run>\\*+)(?P<quote>[\"'])")
CLOSED_VALUE_END = re.compile(r"$|[\s,;&)\]}:>\\]|[\"'](?:$|[\s,;&)\]}:>\\\"'])")
NAME_SEPARATOR = re.compile(r"\s*+[:=]")
WALK_TOKEN = re.compile(r"[\s\"'()\[\]{}]")
BRACKET_TOKEN = re.compile(r"[\"'()\[\]{}]")
QUOTE_WITH_BACKSLASHES = re.compile(r"(?<!\\)\\*+[\"']")
LINE_BREAK = re.compile(r"[\r\n]")
AMBIGUOUS_QUOTE = re.compile(r"\\\\[\"']")


class Reading(Enum):
    EXACT = auto()
    EARLIEST = auto()
    UNQUOTED = auto()


@dataclass(frozen=True)
class BracketClose:
    end: int | None
    stray_quote: bool


@dataclass(frozen=True)
class Span:
    end: int
    resume: int
    closed: bool


@dataclass(frozen=True)
class MaskedValue:
    end: int
    resume: int
    mask: str


def _escape_level(backslashes: int) -> int:
    level = 0
    while backslashes % 2 == 1:
        backslashes //= 2
        level += 1
    return level


def _closes(found: int, run: int, reading: Reading) -> bool:
    if found == run:
        return True
    return reading is Reading.EARLIEST and _escape_level(found) == _escape_level(run)


def _ends_the_search(found: int, run: int, reading: Reading) -> bool:
    if found < run:
        return True
    return reading is Reading.EARLIEST and _escape_level(found) < _escape_level(run)


def _is_sensitive_assignment(text: str, match: re.Match[str]) -> bool:
    quoted, first, last = match.group("quoted", "first", "last")
    if quoted is not None:
        return is_sensitive(quoted)
    candidates = {last, f"{first or ''}{last}", last.rpartition(".")[2]}
    start = match.start("last")
    if start > 0 and text[start - 1] == "\\":
        candidates.add(last[1:])
    return any(is_sensitive(candidate) for candidate in candidates)


class ValueScanner:
    def __init__(self, text: str, *, truncated: bool) -> None:
        self._text = text
        self._truncated = truncated
        self._walk_ends: dict[int, int] = {}
        self._line = (0, -1)
        self._literal_ends: dict[int, int] = {}
        self._bracket_ends: dict[tuple[int, Reading], BracketClose] = {}
        self._bracket_budget = max(MIN_BRACKET_BUDGET, len(text))

    @cached_property
    def _readings(self) -> tuple[Reading, ...]:
        if AMBIGUOUS_QUOTE.search(self._text):
            return Reading.EXACT, Reading.EARLIEST
        return (Reading.EXACT,)

    @cached_property
    def _walk_tokens(self) -> list[int]:
        return [match.start() for match in WALK_TOKEN.finditer(self._text)]

    def _line_end(self, start: int) -> int:
        known_from, known_end = self._line
        if not known_from <= start <= known_end:
            match = LINE_BREAK.search(self._text, start)
            self._line = (start, match.start() if match else len(self._text))
        return self._line[1]

    def _backslashes_before(self, position: int, floor: int) -> int:
        segment = self._text[floor:position]
        return len(segment) - len(segment.rstrip("\\"))

    @cached_property
    def _quotes(self) -> dict[str, tuple[list[int], list[int]]]:
        found: dict[str, tuple[list[int], list[int]]] = {quote: ([], []) for quote in QUOTES}
        for match in QUOTE_WITH_BACKSLASHES.finditer(self._text):
            position = match.end() - 1
            positions, backslashes = found[self._text[position]]
            positions.append(position)
            backslashes.append(position - match.start())
        return found

    def _quote_close(self, start: int, quote: str, run: int, reading: Reading) -> int | None:
        positions, backslashes = self._quotes[quote]
        for index in range(bisect_left(positions, start), len(positions)):
            position = positions[index]
            found = min(backslashes[index], position - start)
            if _closes(found, run, reading):
                return position + 1
            if _ends_the_search(found, run, reading):
                return None
        return None

    def _bracket_close(self, start: int, reading: Reading) -> BracketClose:
        key = (start, reading)
        if key in self._bracket_ends:
            return self._bracket_ends[key]
        opened: list[tuple[int, int]] = []
        stray_quotes = 0
        floor = start
        while (match := BRACKET_TOKEN.search(self._text, floor)) is not None:
            self._bracket_budget -= 1
            if self._bracket_budget < 0:
                return BracketClose(len(self._text), stray_quote=False)
            position = match.start()
            char = self._text[position]
            end = position + 1
            if char in OPENING_BRACKETS:
                opened.append((position, stray_quotes))
            elif char in CLOSING_BRACKETS:
                opener, strays_before = opened.pop()
                close = BracketClose(end, stray_quote=stray_quotes > strays_before)
                self._bracket_ends[(opener, reading)] = close
                if not opened:
                    return close
            elif reading is not Reading.UNQUOTED:
                run = self._backslashes_before(position, floor)
                literal_end = self._quote_close(end, char, run, reading)
                stray_quotes += literal_end is None
                end = literal_end or end
            floor = end
        unclosed = BracketClose(None, stray_quote=stray_quotes > 0)
        self._bracket_ends.update({(opener, reading): unclosed for opener, _ in opened})
        return unclosed

    def _span(self, start: int, closes: list[int | None]) -> Span:
        found = [close for close in closes if close is not None]
        line_end = self._line_end(start)
        if closes[0] is not None:
            return Span(end=max(found), resume=min([line_end, *found]), closed=True)
        fallback = len(self._text) if self._truncated else line_end
        return Span(end=max([fallback, *found]), resume=start, closed=False)

    def _quoted(self, start: int, quote: str, run: int) -> Span:
        closes = [self._quote_close(start, quote, run, reading) for reading in self._readings]
        return self._span(start, closes)

    def _bracketed(self, start: int) -> Span:
        results = [self._bracket_close(start, reading) for reading in self._readings]
        closes = [result.end for result in results]
        misquoted = closes[0] is None or any(result.stray_quote for result in results)
        if closes[0] is None:
            closes[0] = self._bracket_close(start, Reading.UNQUOTED).end
        span = self._span(start, closes)
        if misquoted:
            return Span(max(span.end, self._line_end(start)), span.resume, span.closed)
        return span

    def _next_in_word(self, position: int, floor: int) -> tuple[int, bool]:
        char = self._text[position]
        if char in OPENING_BRACKETS:
            span = self._bracketed(position)
            return span.end, not span.closed
        after = position + 1
        if char in QUOTES and after < len(self._text) and not self._text[after].isspace():
            run = self._backslashes_before(position, floor)
            close = self._quote_close(after, char, run, Reading.EXACT)
            if close is not None and close <= self._line_end(after):
                return close, False
        return after, False

    def _word_end(self, start: int) -> int:
        visited: list[int] = []
        position, finished = start, False
        while not finished:
            index = bisect_left(self._walk_tokens, position)
            if index == len(self._walk_tokens):
                position = len(self._text)
                break
            token = self._walk_tokens[index]
            if token in self._walk_ends or self._text[token].isspace():
                position = self._walk_ends.get(token, token)
                break
            visited.append(token)
            position, finished = self._next_in_word(token, position)
        self._walk_ends.update(dict.fromkeys(visited, position))
        return position

    def _after_closed(self, end: int) -> int:
        return end if CLOSED_VALUE_END.match(self._text, end) else self._word_end(end)

    def _last_adjacent_literal_end(self, end: int) -> int:
        visited: list[int] = []
        while end not in self._literal_ends:
            visited.append(end)
            match = ADJACENT_LITERAL.match(self._text, end)
            if match is None:
                break
            start, quote, run = match.end(), match["quote"], len(match["run"])
            close = self._quote_close(start, quote, run, Reading.EXACT)
            if close is None:
                close = self._quote_close(start, quote, run, Reading.EARLIEST)
            if close is None:
                break
            end = close
        last = self._literal_ends.get(end, end)
        self._literal_ends.update(dict.fromkeys(visited, last))
        return last

    def _triple_quoted_end(self, start: int, delimiter: str) -> int:
        closing = 3 * delimiter
        close = self._text.find(closing, start)
        return self._span(start, [None if close == -1 else close + len(closing)]).end

    def _literal(self, start: int, quote_at: int) -> MaskedValue:
        text = self._text
        quote = text[quote_at]
        token = text[start : quote_at + 1]
        run = self._backslashes_before(quote_at, start)
        span = self._quoted(quote_at + 1, quote, run)
        if not span.closed:
            return MaskedValue(span.end, span.resume, f"{token}{REDACTED}")
        delimiter = text[quote_at - run : quote_at + 1]
        end = self._after_closed(self._last_adjacent_literal_end(span.end))
        if text.startswith(2 * delimiter, quote_at + 1):
            end = max(end, self._triple_quoted_end(quote_at + 1 + 2 * len(delimiter), delimiter))
        is_a_name = NAME_SEPARATOR.match(text, span.end) is not None
        resume = start if is_a_name else span.resume
        return MaskedValue(end, resume, f"{token}{REDACTED}{delimiter}")

    def value(self, start: int, name_quote: str) -> MaskedValue:
        text = self._text
        mask = f"{name_quote}{REDACTED}{name_quote}"
        scheme = AUTH_SCHEME_PREFIX.match(text, start)
        if scheme is not None:
            return MaskedValue(self.value(scheme.end(), name_quote).end, start, mask)
        if text.startswith(REDACTED, start):
            after = start + len(REDACTED)
            end = after if MARKER_END.match(text, after) else self._word_end(after)
            return MaskedValue(end, start, mask)
        prefix = LITERAL_PREFIX.match(text, start)
        quote = QUOTE_AFTER_BACKSLASHES.match(text, prefix.end() if prefix else start)
        if quote is not None:
            return self._literal(start, quote.end() - 1)
        if text[start] in OPENING_BRACKETS:
            span = self._bracketed(start)
            if not span.closed:
                return MaskedValue(span.end, span.resume, mask)
            end = self._after_closed(span.end) if name_quote else self._word_end(span.end)
            return MaskedValue(end, span.resume, mask)
        return MaskedValue(max(start + 1, self._word_end(start)), start, mask)


def mask_assignments(text: str, *, truncated: bool) -> str:
    scanner = ValueScanner(text, truncated=truncated)
    pieces: list[str] = []
    copied = position = 0
    while (match := ASSIGNMENT.search(text, position)) is not None:
        position = match.end()
        if position == len(text) or not _is_sensitive_assignment(text, match):
            continue
        value = scanner.value(position, match.group("quote") or "")
        if position >= copied:
            pieces += [text[copied:position], value.mask]
        copied = max(copied, value.end)
        position = max(position, value.resume)
    pieces.append(text[copied:])
    return "".join(pieces)
