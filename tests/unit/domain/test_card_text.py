import pytest
from app.domain.card_text import plain_text, text_for_checksum
from app.domain.markup import Token, clean_source, parse_markup

IMAGE = "0193f6d0-7c1a-7e52-9b1f-3d2c4b5a6978"
AUDIO = "0193f6d1-7c1a-7e52-9b1f-3d2c4b5a6978"


def cloze_tokens(source: str) -> list[Token]:
    return parse_markup(clean_source(source), clozes=True)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("**a** *b* ***c***", "a b c"),
        ("**a", "**a"),
        ("uno\ndos\r\ntres", "uno dos tres"),
        ("- uno\n- dos", "uno dos"),
        ("{漢字|かんじ}を", "漢字を"),
        ("{{c1::Madrid::ciudad}}", "Madrid"),
        ("{{c1::std::vector::tipo}}", "std::vector"),
        ("{{c1::a", "{{c1::a"),
        (f"a ![un gato](media:{IMAGE})", "a un gato"),
        (f"a[audio](media:{AUDIO})", "a"),
        ("<b>a</b> &amp;", "<b>a</b> &amp;"),
    ],
)
def test_ac1_plain_text_has_no_marks(source: str, expected: str) -> None:
    assert plain_text(cloze_tokens(source)) == expected


def test_checksum_text_is_the_field_as_typed() -> None:
    source = f" \n**{{漢|か}}** \\* {{{{c1::a::b}}}}\r\n- [audio](media:{AUDIO.upper()})\t"

    assert text_for_checksum(source) == source.strip()


def test_checksum_text_is_nfc() -> None:
    composed = "caf\N{LATIN SMALL LETTER E WITH ACUTE}"

    assert text_for_checksum("cafe\N{COMBINING ACUTE ACCENT}") == composed
    assert text_for_checksum(composed) == composed


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("gato", "Gato"),
        ("**gato**", "gato"),
        ("2*3*4", "234"),
        ("\N{LATIN SMALL LIGATURE FI}", "fi"),
        ("\N{FULLWIDTH LATIN SMALL LETTER A}", "a"),
        ("{人気|にんき}", "{人気|ひとけ}"),
        ("{{c1::a::pista}}", "{{c1::a}}"),
        ("{{c1::std::vector}}", "{{c1::std::string}}"),
        ("{{c1::a}} b", "a {{c1::b}}"),
        ("{{c1::a}}", "{{c2::a}}"),
        (f"[audio](media:{AUDIO})", f"[audio](media:{IMAGE})"),
        (f"![a](media:{AUDIO})", f"![a](media:{IMAGE})"),
        ("a\nb", "a b"),
    ],
)
def test_checksum_text_tells_different_notes_apart(first: str, second: str) -> None:
    assert text_for_checksum(first) != text_for_checksum(second)
