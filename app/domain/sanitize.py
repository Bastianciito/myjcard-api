import re
import unicodedata
from html import unescape

import nh3

MAX_HTML_CHARS = 200_000
MAX_HTML_TAGS = 10_000
MAX_FORMATTING_COPIES = 1_000_000

ALLOWED_TAGS = frozenset(
    {
        *("abbr", "b", "br", "cite", "code", "del", "em", "i", "ins", "kbd", "mark", "q", "s"),
        *("small", "span", "strong", "sub", "sup", "u", "wbr"),
        *("blockquote", "details", "div", "figcaption", "figure", "hr", "p", "pre", "summary"),
        *("h1", "h2", "h3", "h4", "h5", "h6"),
        *("dd", "dl", "dt", "li", "ol", "ul"),
        *("caption", "col", "colgroup", "table", "tbody", "td", "tfoot", "th", "thead", "tr"),
        *("rp", "rt", "ruby"),
        *("audio", "img"),
    }
)
ALLOWED_ATTRIBUTES = {
    "*": {"class", "dir", "lang"},
    "audio": {"src"},
    "col": {"span"},
    "colgroup": {"span"},
    "img": {"alt", "height", "src", "width"},
    "ol": {"start"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan"},
}
DROPPED_WITH_CONTENT = frozenset(
    {
        *("iframe", "math", "noembed", "noframes", "noscript", "object", "script", "select"),
        *("style", "svg", "template", "textarea", "title", "xmp"),
    }
)
MEDIA_REFERENCE = re.compile(
    r"media:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE
)
SANITIZED_MEDIA = re.compile(r'<(?:img|audio)(?: [a-z]+="[^"]*")*? src="media:')
SANITIZED_AUDIO = re.compile(r'<audio(?: [a-z]+="[^"]*")*? src="media:([0-9a-f-]{36})"')
SURROGATE = re.compile("[\ud800-\udfff]")
TAG = re.compile(r"<[a-zA-Z/!?]")
FORMATTING_WITH_ATTRIBUTES = re.compile(
    r"<(?:a|b|big|code|em|font|i|nobr|s|small|strike|strong|tt|u)[\s/]", re.IGNORECASE
)


class HtmlLimitError(ValueError):
    code = "html_too_large"

    def __init__(self) -> None:
        super().__init__("the HTML exceeds the size or complexity limit")


def _keep_media_references(_tag: str, attribute: str, value: str) -> str | None:
    if attribute != "src":
        return value
    return value.lower() if MEDIA_REFERENCE.fullmatch(value) else None


def _cleaner(tags: frozenset[str], dropped_with_content: frozenset[str]) -> nh3.Cleaner:
    return nh3.Cleaner(
        tags=tags,
        clean_content_tags=dropped_with_content,
        attributes={
            tag: names
            for tag, names in ALLOWED_ATTRIBUTES.items()
            if tag not in dropped_with_content
        },
        attribute_filter=_keep_media_references,
        strip_comments=True,
        link_rel=None,
        url_schemes={"media"},
        url_relative="deny",
    )


_FULL = _cleaner(ALLOWED_TAGS, DROPPED_WITH_CONTENT)
_WITHOUT_AUDIO = _cleaner(ALLOWED_TAGS - {"audio"}, DROPPED_WITH_CONTENT | {"audio"})
_TEXT_ONLY = _cleaner(frozenset(), DROPPED_WITH_CONTENT)


def _check_limits(html: str) -> None:
    if len(html) > MAX_HTML_CHARS:
        raise HtmlLimitError
    tags = len(TAG.findall(html))
    formatting = len(FORMATTING_WITH_ATTRIBUTES.findall(html))
    if tags > MAX_HTML_TAGS or tags * formatting > MAX_FORMATTING_COPIES:
        raise HtmlLimitError


def _clean(cleaner: nh3.Cleaner, html: str) -> str:
    _check_limits(html)
    cleaned = cleaner.clean(SURROGATE.sub("\N{REPLACEMENT CHARACTER}", html))
    _check_limits(cleaned)
    return cleaned


def sanitize_html(html: str) -> str:
    return _clean(_FULL, html)


def sanitize_and_extract_audio(html: str) -> tuple[str, tuple[str, ...]]:
    sanitized = sanitize_html(html)
    return _clean(_WITHOUT_AUDIO, sanitized), tuple(SANITIZED_AUDIO.findall(sanitized))


def plain_text(html: str) -> str:
    return unescape(_clean(_TEXT_ONLY, html))


def has_content(html: str) -> bool:
    sanitized = sanitize_html(html)
    return SANITIZED_MEDIA.search(sanitized) is not None or any(
        not char.isspace() and unicodedata.category(char) not in {"Cc", "Cf"}
        for char in plain_text(sanitized)
    )
