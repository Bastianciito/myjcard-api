from collections import Counter
from uuid import UUID

import pytest
from app.domain.queue import CardCounts, DeckTree, NewCard, StudyDeck
from app.domain.queue.builder import within_limits
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.unit.domain.queue.strategies import collections, deck, deck_id, forests, new_card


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


@settings(deadline=None, max_examples=400)
@given(collections())
def test_ac_wp106_a_counter_is_the_number_of_cards_that_the_queue_would_take(
    collection: tuple[list[StudyDeck], list[object], UUID],
) -> None:
    decks, cards, selected = collection
    tree = DeckTree(decks)
    offered = [
        new_card(number, position=number, in_deck=card.deck_id.int)
        for number, card in enumerate(cards)
        if isinstance(card, NewCard)
    ]
    inside = [card for card in offered if card.deck_id in tree.subtree(selected)]

    taken = within_limits(inside, tree, lambda counts: counts.new)
    available = Counter(card.deck_id for card in offered)

    assert tree.capped_count(selected, available, lambda counts: counts.new) == len(taken)


def test_ac_wp106_a_counter_is_capped_by_the_deck_its_subdecks_and_its_parents() -> None:
    tree = DeckTree([deck(1, new=4), deck(2, 1, new=3), deck(3, 2, new=2), deck(4, 2)])
    available = {deck_id(1): 9, deck_id(2): 1, deck_id(3): 9, deck_id(4): 0}

    assert tree.capped_count(deck_id(2), available, lambda counts: counts.new) == 3
    assert tree.capped_count(deck_id(3), available, lambda counts: counts.new) == 2
    assert tree.capped_count(deck_id(4), available, lambda counts: counts.new) == 0
    assert tree.capped_count(deck_id(1), available, lambda counts: counts.new) == 4


def test_ac_wp106_the_counters_of_all_decks_are_those_of_each_one() -> None:
    tree = DeckTree([deck(1, new=4), deck(2, 1, new=3), deck(3, 2, new=2), deck(4, 2), deck(5)])
    available = {deck_id(1): 9, deck_id(2): 1, deck_id(3): 9, deck_id(5): 7}

    everything = tree.capped_counts(available, lambda counts: counts.new)

    assert everything == {
        deck_id(number): tree.capped_count(deck_id(number), available, lambda counts: counts.new)
        for number in range(1, 6)
    }
