import unicodedata

import pytest
from app.domain.text_rules import (
    clean_deck_name,
    clean_name,
    clean_source,
    split_deck_path,
    to_nfc,
)
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.support.timing import assert_within_cpu_budget

TRICKY = st.text(
    st.sampled_from(
        "aeAE \u0300\u0301\u0316\u0344\u0f71\u0f73\u0f81\u1100\u1161\u11a8\uac00が\u3099"
    ),
    max_size=40,
)


@settings(deadline=None, max_examples=500)
@given(st.one_of(TRICKY, st.text(max_size=40)))
def test_ac_wp106_text_is_converted_to_the_nfc_of_unicode(text: str) -> None:
    assert to_nfc(text) == unicodedata.normalize("NFC", text)


@pytest.mark.parametrize("marks", ["\u0301\u0316", "\u0f73", "\u0344\u0316"])
def test_ac_wp106_hostile_combining_marks_are_converted_in_linear_time(marks: str) -> None:
    hostile = "a" + marks * 200_000

    assert_within_cpu_budget(to_nfc, hostile)


def test_ac_wp106_a_name_is_converted_to_nfc_without_outer_spaces() -> None:
    assert clean_name("\u3000 Japone\u0301s \u00a0") == "Japonés"
    assert clean_name("a" * 100) == "a" * 100
    assert clean_name("e\u0301" * 100) == "é" * 100


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "a" * 101, "a\x00", "a\tb", "\ta", "a\x7f", "a\x9f", "a\ud800", "a" * 100_000],
)
def test_ac_wp106_a_name_with_control_characters_surrogates_or_no_length_is_refused(
    raw: str,
) -> None:
    with pytest.raises(ValueError, match=r"characters|text"):
        clean_name(raw)


@pytest.mark.parametrize("raw", ["A::B", ":A", "A:", " :A"])
def test_ac_wp106_a_deck_name_cannot_look_like_a_path(raw: str) -> None:
    with pytest.raises(ValueError, match="::"):
        clean_deck_name(raw)


def test_ac_wp106_a_full_deck_name_is_split_by_the_same_rules() -> None:
    assert split_deck_path(" Japone\u0301s :: a:b ") == ("Japonés", "a:b")


@pytest.mark.parametrize("raw", ["", "A::", "::A", "A:::B", "::".join("x" * 11), "x" * 5000])
def test_ac_wp106_a_full_name_that_no_deck_can_have_is_refused(raw: str) -> None:
    with pytest.raises(ValueError, match=r"deck|characters"):
        split_deck_path(raw)


def test_ac_wp106_a_template_is_converted_to_nfc_and_keeps_its_spaces() -> None:
    assert clean_source(" e\u0301\n") == " é\n"
    assert clean_source("a" * 20_000) == "a" * 20_000


@pytest.mark.parametrize("raw", ["a" * 20_001, "a\x00", "\udfff", "a" * 100_000])
def test_ac_wp106_a_template_too_long_or_not_storable_is_refused(raw: str) -> None:
    with pytest.raises(ValueError, match=r"characters|text"):
        clean_source(raw)


def test_ac_wp106_combining_marks_in_the_middle_of_a_text_are_sorted_in_linear_time() -> None:
    hostile = "a" + "\u0301\u0316" * 200_000 + "b"

    assert_within_cpu_budget(to_nfc, hostile)
