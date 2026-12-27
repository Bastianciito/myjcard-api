import unicodedata

from app.domain.markup import UNSTORABLE
from app.domain.text_rules import LONGEST_RAW_PER_CHAR, to_nfc

MAX_TAG_CHARS = 100


def clean_tag(raw: str) -> str:
    if len(raw) > MAX_TAG_CHARS * LONGEST_RAW_PER_CHAR or UNSTORABLE.search(raw):
        raise ValueError("not a tag")
    tag = to_nfc(to_nfc(raw).lower())
    if not 1 <= len(tag) <= MAX_TAG_CHARS:
        raise ValueError(f"must be 1 to {MAX_TAG_CHARS} characters")
    if any(char.isspace() or unicodedata.category(char) == "Cc" for char in tag):
        raise ValueError("must be text without spaces or control characters")
    return tag
