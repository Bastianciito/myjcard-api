from datetime import date, timedelta
from uuid import uuid4

import pytest
from app.domain.queue import LogicalDay, NewCard, StudiedCard
from app.domain.scheduling import CardState
from app.domain.study import (
    MAX_BATCH_CHARS,
    BuryRules,
    fits_the_batch,
    is_buried_with_its_sibling,
    warns_of_leech,
)

from tests.unit.domain.scheduling.strategies import NOW

TODAY = LogicalDay(date=date(2026, 12, 24), start=NOW, end=NOW + timedelta(days=1))
ALL = BuryRules(new=True, review=True, interday=True)
NONE = BuryRules(new=False, review=False, interday=False)


def new_card(**marks: object) -> NewCard:
    return NewCard(card_id=uuid4(), deck_id=uuid4(), new_position=1, **marks)  # type: ignore[arg-type]


def studied(state: CardState, due: timedelta, interval: timedelta) -> StudiedCard:
    return StudiedCard(
        card_id=uuid4(),
        deck_id=uuid4(),
        state=state,
        due=NOW + due,
        last_review=NOW + due - interval,
    )


@pytest.mark.parametrize(
    ("lapses", "threshold", "expected"),
    [
        (7, 8, False),
        (8, 8, True),
        (9, 8, False),
        (11, 8, False),
        (12, 8, True),
        (16, 8, True),
        (1, 1, True),
        (2, 1, True),
        (3, 3, True),
        (4, 3, False),
        (5, 3, True),
    ],
)
def test_wp108_leech_warns_at_the_threshold_and_then_every_half(
    lapses: int, threshold: int, *, expected: bool
) -> None:
    assert warns_of_leech(lapses - 1, lapses, threshold) is expected


def test_wp108_leech_needs_a_new_lapse() -> None:
    assert not warns_of_leech(8, 8, 8)


@pytest.mark.parametrize(
    ("card", "rules", "expected"),
    [
        (new_card(), BuryRules(new=True, review=False, interday=False), True),
        (new_card(), BuryRules(new=False, review=True, interday=True), False),
        (studied(CardState.REVIEW, timedelta(0), timedelta(days=3)), ALL, True),
        (studied(CardState.REVIEW, timedelta(days=1), timedelta(days=3)), ALL, False),
        (studied(CardState.REVIEW, timedelta(0), timedelta(days=3)), NONE, False),
        (studied(CardState.LEARNING, timedelta(0), timedelta(days=1)), ALL, True),
        (studied(CardState.RELEARNING, timedelta(0), timedelta(days=2)), ALL, True),
        (studied(CardState.LEARNING, timedelta(0), timedelta(minutes=10)), ALL, False),
        (new_card(suspended=True), ALL, False),
        (new_card(buried_until=date(2026, 12, 25)), ALL, False),
        (new_card(buried_until=date(2026, 12, 24)), ALL, True),
    ],
)
def test_wp108_sibling_bury_follows_the_rules_of_the_preset(
    card: NewCard | StudiedCard, rules: BuryRules, *, expected: bool
) -> None:
    assert is_buried_with_its_sibling(card, rules, TODAY) is expected


def test_wp108_batch_size_always_takes_the_first_card() -> None:
    assert fits_the_batch(used=0, cards=0, size=MAX_BATCH_CHARS + 1)
    assert fits_the_batch(used=MAX_BATCH_CHARS - 5, cards=1, size=5)
    assert not fits_the_batch(used=MAX_BATCH_CHARS - 5, cards=1, size=6)
