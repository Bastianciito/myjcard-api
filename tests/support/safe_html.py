import re
from html.parser import HTMLParser

SAFE_ATTRIBUTES = {
    "abbr": "",
    "audio": "src",
    "b": "",
    "blockquote": "",
    "br": "",
    "caption": "",
    "cite": "",
    "code": "",
    "col": "span",
    "colgroup": "span",
    "dd": "",
    "del": "",
    "details": "",
    "div": "",
    "dl": "",
    "dt": "",
    "em": "",
    "figcaption": "",
    "figure": "",
    "h1": "",
    "h2": "",
    "h3": "",
    "h4": "",
    "h5": "",
    "h6": "",
    "hr": "",
    "i": "",
    "img": "alt height src width",
    "ins": "",
    "kbd": "",
    "li": "",
    "mark": "",
    "ol": "start",
    "p": "",
    "pre": "",
    "q": "",
    "rp": "",
    "rt": "",
    "ruby": "",
    "s": "",
    "small": "",
    "span": "",
    "strong": "",
    "sub": "",
    "summary": "",
    "sup": "",
    "table": "",
    "tbody": "",
    "td": "colspan rowspan",
    "tfoot": "",
    "th": "colspan rowspan",
    "thead": "",
    "tr": "",
    "u": "",
    "ul": "",
    "wbr": "",
}
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
CANONICAL_TAG = re.compile(r'</?[a-z][a-z0-9]*(?: [a-z]+="[^"<>]*")*>')


class UnsafeMarkupFinder(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.problems: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in SAFE_ATTRIBUTES:
            self.problems.append(f"tag {tag}")
            return
        allowed = {"class", "dir", "lang", *SAFE_ATTRIBUTES[tag].split()}
        for name, value in attrs:
            if name not in allowed:
                self.problems.append(f"attribute {name}")
            if name == "src" and not re.fullmatch(f"media:{UUID}", value or ""):
                self.problems.append(f"src {value}")

    def handle_comment(self, data: str) -> None:
        self.problems.append(f"comment {data}")

    def handle_decl(self, decl: str) -> None:
        self.problems.append(f"declaration {decl}")

    def unknown_decl(self, data: str) -> None:
        self.problems.append(f"declaration {data}")

    def handle_pi(self, data: str) -> None:
        self.problems.append(f"processing instruction {data}")


def unsafe_markup(html: str) -> list[str]:
    finder = UnsafeMarkupFinder()
    finder.feed(html)
    finder.close()
    if re.search("[<>]", CANONICAL_TAG.sub("", html)):
        finder.problems.append("markup that a browser may read in another way")
    return finder.problems
