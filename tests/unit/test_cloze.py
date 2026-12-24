import pytest
from app.domain.cloze import cloze_numbers, render_cloze
from hypothesis import given, settings
from hypothesis import strategies as st

HIDDEN = '<span class="cloze">[...]</span>'


def shown(text: str) -> str:
    return f'<span class="cloze">{text}</span>'


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("", ()),
        ("sin huecos", ()),
        ("{{c1::a}}", (1,)),
        ("{{c3::a}} {{c1::b}} {{c3::c}}", (1, 3)),
        ("{{c1::a {{c2::b}}}}", (1, 2)),
        ("{{c999::a}}", (999,)),
        ("{{c0::a}} {{c01::a}} {{c1000::a}} {{c::a}} {{C1::a}} {{c1:a}}", ()),
        ("{{c\N{ARABIC-INDIC DIGIT ONE}::a}}", ()),
        ("{{c1::sin cerrar", ()),
        ("{{c2::a {{c1::b}}", (1,)),
        ("a}} {{c1::b}}", (1,)),
        (f"{{{{c{'9' * 5000}::a}}}}", ()),
    ],
)
def test_ac1_cloze_numbers(text: str, numbers: tuple[int, ...]) -> None:
    assert cloze_numbers(text) == numbers


@pytest.mark.parametrize(
    ("text", "number", "front", "back"),
    [
        ("a {{c1::b}} c", 1, f"a {HIDDEN} c", f"a {shown('b')} c"),
        ("{{c1::a}} {{c2::b}}", 2, f"a {HIDDEN}", f"a {shown('b')}"),
        ("{{c1::a}} {{c1::b}}", 1, f"{HIDDEN} {HIDDEN}", f"{shown('a')} {shown('b')}"),
        ("{{c1::a {{c2::b}} c}}", 1, HIDDEN, shown("a b c")),
        ("{{c1::a {{c2::b}} c}}", 2, f"a {HIDDEN} c", f"a {shown('b')} c"),
        ("{{c1::a {{c1::b}} c}} d", 1, f"{HIDDEN} d", f"{shown('a b c')} d"),
        ("{{c1::std::vector}}", 1, HIDDEN, shown("std::vector")),
        ("{{c1::a\nb}}", 1, HIDDEN, shown("a\nb")),
        ("{{c1::a}} {{c2::b", 1, f"{HIDDEN} {{{{c2::b", f"{shown('a')} {{{{c2::b"),
        ("{{c1::a}} b}}", 1, f"{HIDDEN} b}}}}", f"{shown('a')} b}}}}"),
        ("{{c1::a}}", 2, "", ""),
        ("a", 1, "", ""),
    ],
)
def test_ac1_cloze_hides_on_the_front_and_reveals_on_the_back(
    text: str, number: int, front: str, back: str
) -> None:
    assert render_cloze(text, number, revealed=False) == front
    assert render_cloze(text, number, revealed=True) == back


@settings(deadline=None)
@given(
    st.lists(st.sampled_from(["{{c1::", "{{c2::", "}}", "a", "b", "{", "}", ":"]), max_size=30).map(
        "".join
    )
)
def test_ac1_revealed_cloze_only_loses_its_markers(text: str) -> None:
    for number in cloze_numbers(text):
        revealed = render_cloze(text, number, revealed=True)
        plain = revealed.replace('<span class="cloze">', "").replace("</span>", "")
        assert plain.count("a") == text.count("a")
        assert plain.count("b") == text.count("b")
        assert render_cloze(text, number, revealed=False).count("[...]") >= 1


def test_ac1_the_front_never_holds_the_hidden_text() -> None:
    text = "{{c1::secreto {{c2::x}} secreto}} {{c3::{{c1::secreto}}}}"

    assert "secreto" not in render_cloze(text, 1, revealed=False)


def test_ac1_deeply_nested_cloze_does_not_overflow() -> None:
    text = "{{c1::" * 20_000 + "x" + "}}" * 20_000

    assert render_cloze(text, 1, revealed=False) == HIDDEN
