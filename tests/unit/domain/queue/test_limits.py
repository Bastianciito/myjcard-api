from uuid import UUID

import pytest
from app.domain.queue import CardCounts, DeckTree, StudyDeck
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.unit.domain.queue.strategies import deck, deck_id, forests


def allowances(*decks: StudyDeck) -> dict[int, CardCounts]:
    tree = DeckTree(decks)
    return {item.deck_id.int: tree.allowance(item.deck_id) for item in decks}


def test_limits_take_away_what_was_answered_today() -> None:
    assert allowances(deck(1, new=20, reviews=200, new_answered=3, reviews_answered=50)) == {
        1: CardCounts(new=17, reviews=150)
    }


def test_limits_are_never_negative_after_the_preset_is_lowered() -> None:
    assert allowances(deck(1, new=5, reviews=0, new_answered=9, reviews_answered=1)) == {
        1: CardCounts(new=0, reviews=0)
    }


def test_parent_capping_a_subdeck_gets_no_more_than_its_parent() -> None:
    result = allowances(deck(1, new=5, reviews=9), deck(2, 1, new=20, reviews=3))

    assert result[2] == CardCounts(new=5, reviews=3)


def test_parent_capping_a_looser_middle_deck_does_not_hide_the_grandparent() -> None:
    result = allowances(deck(1, new=2), deck(2, 1, new=50), deck(3, 2, new=30))

    assert result[3].new == 2


def test_parent_capping_answers_in_a_sibling_use_up_the_limit_of_the_parent() -> None:
    result = allowances(
        deck(1, new=5), deck(2, 1, new=5, new_answered=4), deck(3, 1, new=5), deck(4, new=5)
    )

    assert {number: item.new for number, item in result.items()} == {1: 1, 2: 1, 3: 1, 4: 5}


def test_limits_subtree_has_the_deck_and_everything_below_it() -> None:
    tree = DeckTree([deck(4, 3), deck(3, 1), deck(1), deck(2, 1), deck(5)])

    assert tree.subtree(deck_id(3)) == {deck_id(3), deck_id(4)}
    assert tree.subtree(deck_id(1)) == {deck_id(number) for number in (1, 2, 3, 4)}


def test_limits_accept_a_very_deep_tree() -> None:
    depth = 2_000
    chain = [deck(0, new=1), *(deck(number, number - 1) for number in range(1, depth))]

    assert DeckTree(reversed(chain)).allowance(deck_id(depth - 1)).new == 1


@pytest.mark.parametrize(
    ("decks", "message"),
    [
        ([deck(1, 2)], "parent"),
        ([deck(1), deck(1)], "twice"),
        ([deck(1, 1)], "cycle"),
        ([deck(3), deck(1, 2), deck(2, 1)], "cycle"),
    ],
)
def test_limits_refuse_decks_that_are_not_a_tree(decks: list[StudyDeck], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        DeckTree(decks)


@pytest.mark.parametrize("name", ["new", "reviews", "new_answered", "reviews_answered"])
def test_limits_refuse_negative_numbers(name: str) -> None:
    with pytest.raises(ValueError, match="negative"):
        deck(1, **{name: -1})


@settings(deadline=None)
@given(forests(), st.data())
def test_parent_capping_never_grows_on_the_way_down(
    decks: list[StudyDeck], data: st.DataObject
) -> None:
    tree = DeckTree(decks)
    child = data.draw(st.sampled_from(decks))
    allowance = tree.allowance(child.deck_id)
    parent: UUID | None = child.parent_id

    assert allowance.new <= child.new_per_day
    assert allowance.reviews <= child.reviews_per_day
    if parent is not None:
        assert allowance.new <= tree.allowance(parent).new
        assert allowance.reviews <= tree.allowance(parent).reviews
