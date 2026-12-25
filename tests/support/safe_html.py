import re
from html.parser import HTMLParser

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ESCAPED_TEXT = r"(?:[^<>\"'&]|&(?:amp|lt|gt|quot|#x27);)*+"
RENDERED_TAG = re.compile(
    r"</?(?:strong|em|ul|li|ruby|rt|summary)>|<br>|</span>|</details>"
    r'|<span class="cloze">'
    r'|<details class="hint" data-hint="[1-9][0-9]*">'
    rf'|<img src="/api/v1/media/{UUID}" alt="{ESCAPED_TEXT}">'
)
VOID_TAGS = {"br", "img"}


class NestingChecker(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.opened: list[str] = []
        self.problems: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "li" and self.opened[-1:] != ["ul"]:
            self.problems.append(f"li {attrs} outside ul")
        if tag not in VOID_TAGS:
            self.opened.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if not self.opened or self.opened.pop() != tag:
            self.problems.append(f"unexpected </{tag}>")


def unsafe_markup(html: str) -> list[str]:
    text = RENDERED_TAG.sub("", html)
    problems = [] if re.fullmatch(ESCAPED_TEXT, text) else ["markup outside the fixed tags"]
    checker = NestingChecker()
    checker.feed(html)
    checker.close()
    return problems + checker.problems + [f"unclosed {tag}" for tag in checker.opened]
