import pytest
from app.domain.card_text import cloze_numbers, plain_text, text_for_checksum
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


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("**gato**", "gato"),
        ("*gato*", "gato"),
        ("- gato", "gato"),
        ("{猫|ねこ}", "猫"),
        ("  gato\n", "gato"),
        ("uno\r\ndos", "uno\ndos"),
        ("caf\N{LATIN SMALL LETTER E WITH ACUTE}", "cafe\N{COMBINING ACUTE ACCENT}"),
        ("{{c1::a::pista}}", "{{c1::**a**}}"),
        (f"![a](media:{IMAGE})", f"![b](media:{IMAGE.upper()})"),
    ],
)
def test_checksum_text_ignores_format_marks(first: str, second: str) -> None:
    assert text_for_checksum(first) == text_for_checksum(second)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("gato", "Gato"),
        ("{{c1::a}} b", "a {{c1::b}}"),
        ("{{c1::a}}", "{{c2::a}}"),
        (f"[audio](media:{AUDIO})", f"[audio](media:{IMAGE})"),
        (f"![a](media:{AUDIO})", f"![a](media:{IMAGE})"),
        (f"[audio](media:{AUDIO})", ""),
    ],
)
def test_checksum_text_tells_different_notes_apart(first: str, second: str) -> None:
    assert text_for_checksum(first) != text_for_checksum(second)


@pytest.mark.parametrize(
    ("source", "numbers"),
    [
        ("", set()),
        ("sin huecos", set()),
        ("{{c1::a}}", {1}),
        ("{{c3::a}} {{c1::b}} {{c3::c}}", {1, 3}),
        ("{{c1::a {{c2::b}}}}", {1, 2}),
        ("{{c999::a}}", {999}),
        ("{{c0::a}} {{c01::a}} {{c1000::a}} {{c::a}} {{C1::a}} {{c1:a}}", set()),
        ("{{c\N{ARABIC-INDIC DIGIT ONE}::a}}", set()),
        ("{{c1::}} {{c2:: }} {{c3::\n}}", set()),
        ("{{c1::sin cerrar", set()),
        ("{{c2::a {{c1::b}}", {1}),
        ("a}} {{c1::b}}", {1}),
        ("{{c1::{{c2::}} a}}", {1}),
        (f"{{{{c{'9' * 5000}::a}}}}", set()),
    ],
)
def test_ac1_cloze_numbers(source: str, numbers: set[int]) -> None:
    assert cloze_numbers(cloze_tokens(source)) == numbers
