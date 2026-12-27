from typing import Any

import pytest
from app.domain.search import (
    Comparison,
    Condition,
    HasMedia,
    InDeck,
    IsInState,
    LapsesAre,
    MediaKind,
    OfNoteType,
    SearchError,
    StudyState,
    Tagged,
    TextContains,
    parse_query,
)


def terms(query: str) -> list[object]:
    return [condition.term for condition in parse_query(query)]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", []),
        ("  \t ", []),
        ("neko", [TextContains("neko")]),
        ("neko  inu", [TextContains("neko"), TextContains("inu")]),
        ('"two words" x', [TextContains("two words"), TextContains("x")]),
        ('a"b c"d', [TextContains("ab cd")]),
        ("Cafe\u0301", [TextContains("Café")]),
        ("foo:bar", [TextContains("foo:bar")]),
        ('"tag:x"', [TextContains("tag:x")]),
        ('"-x"', [TextContains("-x")]),
        ("a-b", [TextContains("a-b")]),
        ("deck:A::B", [InDeck(("A", "B"))]),
        ('deck:"Mi mazo::Sub"', [InDeck(("Mi mazo", "Sub"))]),
        ("Deck:A", [InDeck(("A",))]),
        ("tag:N5", [Tagged("n5")]),
        ('note:"Básica + inversa"', [OfNoteType("Básica + inversa")]),
        ("is:new", [IsInState(StudyState.NEW)]),
        ("is:due", [IsInState(StudyState.DUE)]),
        ("is:suspended", [IsInState(StudyState.SUSPENDED)]),
        ("has:image", [HasMedia(MediaKind.IMAGE)]),
        ("has:audio", [HasMedia(MediaKind.AUDIO)]),
        ("prop:lapses>3", [LapsesAre(Comparison.MORE, 3)]),
        ("prop:lapses>=3", [LapsesAre(Comparison.AT_LEAST, 3)]),
        ("prop:lapses<3", [LapsesAre(Comparison.LESS, 3)]),
        ("prop:lapses<=3", [LapsesAre(Comparison.AT_MOST, 3)]),
        ("prop:lapses=3", [LapsesAre(Comparison.EQUAL, 3)]),
        ("prop:lapses!=3", [LapsesAre(Comparison.DIFFERENT, 3)]),
    ],
)
def test_ac_wp107_the_search_syntax_is_read(query: str, expected: list[object]) -> None:
    assert terms(query) == expected


def test_ac_wp107_a_minus_negates_a_condition() -> None:
    assert parse_query("-tag:a b --c") == (
        Condition(Tagged("a"), negated=True),
        Condition(TextContains("b"), negated=False),
        Condition(TextContains("-c"), negated=True),
    )


@pytest.mark.parametrize(
    ("query", "position"),
    [
        ('a "open', 2),
        ('tag:"x', 4),
        ("a -", 2),
        ('a ""', 2),
        ("ab deck:", 8),
        ("tag:", 4),
        ('note:""', 5),
        ("is:old", 3),
        ("has:video", 4),
        ("prop:ease>1", 5),
        ("prop:lapses", 5),
        ("prop:lapses>x", 5),
        ("prop:lapses>1234567890", 5),
        ("x deck::a", 7),
        ("deck:a::::b", 5),
        ('tag:"a b"', 4),
        (f"tag:{'x' * 101}", 4),
        (f"note:{'x' * 101}", 5),
        ("ab\x00", 2),
        ("ab\udfff", 2),
        ("x" * 501, 500),
        (" ".join("abcdefghijklmnopqrstu"), 40),
    ],
)
def test_ac_wp107_a_search_badly_written_says_where(query: str, position: int) -> None:
    with pytest.raises(SearchError) as caught:
        parse_query(query)

    assert caught.value.position == position
    assert str(caught.value) == f"error at character {position}"


@pytest.mark.parametrize("query", ["x" * 500, " ".join("a" * 20), "  ".join(["-is:new"] * 20)])
def test_ac_wp107_a_search_at_its_limits_is_read(query: str) -> None:
    assert parse_query(query)


def test_ac_wp107_the_position_counts_characters_and_not_bytes() -> None:
    with pytest.raises(SearchError) as caught:
        parse_query('猫猫 "')

    assert caught.value.position == 3


def test_ac_wp107_a_search_error_keeps_no_search_text() -> None:
    secret = "SearchSecret"
    error: Any = None
    try:
        parse_query(f"deck:{secret}:: ")
    except SearchError as caught:
        error = caught

    assert error is not None
    assert secret not in repr(error) + str(error.__context__) + str(error.__cause__)


def test_ac_wp107_repeated_conditions_count_once() -> None:
    query = " ".join(["a", "-a", "tag:x", "tag:X", "a"] * 8)

    assert parse_query(query) == parse_query("a -a tag:x")


def test_ac_wp107_twenty_one_different_conditions_are_too_many_however_often_repeated() -> None:
    words = " ".join(f"w{number}" for number in range(20))

    assert len(parse_query(f"{words} w0 w19")) == 20
    with pytest.raises(SearchError) as error:
        parse_query(f"{words} w0 w20")
    assert error.value.position == len(words) + 4
