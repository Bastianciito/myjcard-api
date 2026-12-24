import re
from dataclasses import dataclass

CLOZE_TOKEN = re.compile(r"\{\{c([1-9][0-9]{0,2})::|\}\}")
CLOZE_PLACEHOLDER = "[...]"


@dataclass(frozen=True)
class Marker:
    start: int
    end: int
    number: int
    opens: bool


def _markers(text: str) -> list[Marker]:
    markers: list[Marker] = []
    opened: list[re.Match[str]] = []
    for token in CLOZE_TOKEN.finditer(text):
        if token[1] is not None:
            opened.append(token)
        elif opened:
            opening = opened.pop()
            number = int(opening[1])
            markers.append(Marker(opening.start(), opening.end(), number, opens=True))
            markers.append(Marker(token.start(), token.end(), number, opens=False))
    return sorted(markers, key=lambda marker: marker.start)


def cloze_numbers(text: str) -> tuple[int, ...]:
    return tuple(sorted({marker.number for marker in _markers(text)}))


def render_cloze(text: str, number: int, *, revealed: bool) -> str:
    markers = _markers(text)
    if all(marker.number != number for marker in markers):
        return ""
    pieces: list[str] = []
    position = active_depth = 0
    for marker in markers:
        hidden = active_depth > 0 and not revealed
        if not hidden:
            pieces.append(text[position : marker.start])
        position = marker.end
        if marker.number != number:
            continue
        if marker.opens:
            if active_depth == 0:
                pieces.append('<span class="cloze">' + ("" if revealed else CLOZE_PLACEHOLDER))
            active_depth += 1
        else:
            active_depth -= 1
            if active_depth == 0:
                pieces.append("</span>")
    pieces.append(text[position:])
    return "".join(pieces)
