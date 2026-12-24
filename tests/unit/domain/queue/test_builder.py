from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from app.domain.queue import (
    DeckTree,
    LogicalDay,
    NewCard,
    NewReviewMix,
    QueueCard,
    StudiedCard,
    StudyDeck,
    StudyQueue,
    build_queue,
    logical_day,
)
from app.domain.scheduling import CardState
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.unit.domain.queue.strategies import (
    DAY,
    MINUTE,
    NOW,
    TODAY,
    AnyCard,
    collections,
    deck,
    deck_id,
    new_card,
    studied_card,
)

SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)
FIRST_DECK = deck_id(1)
Collection = tuple[list[StudyDeck], list[AnyCard], UUID]


def queue_of(
    cards: Iterable[AnyCard],
    decks: Iterable[StudyDeck] = (deck(1),),
    selected: UUID = FIRST_DECK,
    *,
    now: datetime = NOW,
    day: LogicalDay = TODAY,
    mix: NewReviewMix = NewReviewMix.MIX,
) -> StudyQueue:
    return build_queue(
        cards, tree=DeckTree(decks), deck_id=selected, now=now, day=day, new_review_mix=mix
    )


def numbers(cards: Sequence[QueueCard]) -> list[int]:
    return [card.card_id.int - 1_000 for card in cards]


def queued(*cards: AnyCard, **options: Any) -> list[int]:
    return numbers(queue_of(cards, **options).cards)


def test_order_learning_first_then_due_by_date_then_new_by_position() -> None:
    result = queue_of(
        [
            new_card(1, position=8),
            new_card(2, position=3),
            studied_card(3, due=NOW - DAY),
            studied_card(4, CardState.LEARNING, due=NOW - 2 * DAY, interval=DAY),
            studied_card(5, CardState.LEARNING, due=NOW, interval=MINUTE),
            studied_card(6, CardState.RELEARNING, due=NOW - MINUTE, interval=10 * MINUTE),
            studied_card(7, due=NOW - 3 * DAY),
        ],
        mix=NewReviewMix.REVIEWS_FIRST,
    )

    assert numbers(result.learning) == [6, 5]
    assert numbers(result.due) == [7, 4, 3]
    assert numbers(result.new) == [2, 1]
    assert numbers(result.cards) == [6, 5, 7, 4, 3, 2, 1]


def test_order_does_not_depend_on_the_order_of_the_candidates() -> None:
    cards: list[AnyCard] = [
        *(studied_card(number) for number in range(3)),
        *(new_card(number) for number in range(3, 6)),
        *(studied_card(number, CardState.LEARNING, interval=MINUTE) for number in range(6, 9)),
    ]

    assert queued(*reversed(cards)) == queued(*cards)


@pytest.mark.parametrize(
    ("mix", "expected"),
    [
        (NewReviewMix.MIX, [0, 1, 10, 2, 3, 4, 11, 5]),
        (NewReviewMix.REVIEWS_FIRST, [0, 1, 2, 3, 4, 5, 10, 11]),
        (NewReviewMix.NEW_FIRST, [10, 11, 0, 1, 2, 3, 4, 5]),
    ],
)
def test_order_new_review_mix_places_the_new_cards(mix: NewReviewMix, expected: list[int]) -> None:
    reviews = [studied_card(number) for number in range(6)]
    new = [new_card(number, position=number) for number in (10, 11)]

    assert queued(*new, *reviews, mix=mix) == expected


@pytest.mark.parametrize(("reviews", "new"), [(20, 3), (3, 20), (7, 7), (1, 5), (0, 4), (4, 0)])
def test_order_mix_spreads_new_cards_evenly(reviews: int, new: int) -> None:
    result = queued(
        *(studied_card(number) for number in range(reviews)),
        *(new_card(100 + number, position=number) for number in range(new)),
    )

    for length in range(1, len(result) + 1):
        shown = sum(number >= 100 for number in result[:length])
        assert abs(shown - length * new / (reviews + new)) <= 1


def test_order_mix_still_reaches_new_cards_when_the_queue_is_built_for_every_answer() -> None:
    reviews = [studied_card(number) for number in range(20)]
    new = [new_card(100 + number, position=number) for number in range(4)]
    planned = queued(*reviews, *new)
    pending: list[AnyCard] = [*reviews, *new]
    shown: list[int] = []
    while pending:
        answered_new = sum(number >= 100 for number in shown)
        today = deck(1, new_answered=answered_new, reviews_answered=len(shown) - answered_new)
        head = queue_of(pending, [today]).cards[0]
        shown += numbers([head])
        pending = [card for card in pending if card != head]

    assert shown == planned


@pytest.mark.parametrize("state", [CardState.LEARNING, CardState.RELEARNING])
def test_learn_ahead_reaches_exactly_20_minutes(state: CardState) -> None:
    def card(number: int, due: datetime) -> AnyCard:
        return studied_card(number, state, due=due, interval=30 * MINUTE)

    assert queued(
        card(1, NOW + 20 * MINUTE), card(2, NOW + 20 * MINUTE + SECOND), card(3, NOW + MINUTE)
    ) == [3, 1]


@pytest.mark.parametrize(
    ("mix", "expected"),
    [
        (NewReviewMix.MIX, [1, 2, 5, 6, 7, 3, 4]),
        (NewReviewMix.REVIEWS_FIRST, [1, 2, 5, 7, 6, 3, 4]),
        (NewReviewMix.NEW_FIRST, [1, 2, 6, 5, 7, 3, 4]),
    ],
)
def test_learn_ahead_cards_wait_until_nothing_else_is_left(
    mix: NewReviewMix, expected: list[int]
) -> None:
    def learning(number: int, due: datetime) -> StudiedCard:
        return studied_card(number, CardState.LEARNING, due=due, interval=30 * MINUTE)

    result = queue_of(
        [
            learning(4, NOW + 20 * MINUTE),
            learning(3, NOW + SECOND),
            learning(2, NOW),
            learning(1, NOW - MINUTE),
            studied_card(5),
            studied_card(7),
            new_card(6),
        ],
        mix=mix,
    )

    assert numbers(result.cards) == expected
    assert numbers(result.learning) == [1, 2]
    assert numbers(result.learning_ahead) == [3, 4]
    assert result.learning_count == 4


def test_learn_ahead_crosses_the_day_cut() -> None:
    now = TODAY.end - 5 * MINUTE
    card = studied_card(1, CardState.LEARNING, due=TODAY.end + 5 * MINUTE, interval=10 * MINUTE)

    assert queued(card, now=now) == [1]


def test_learn_ahead_is_not_held_back_by_the_limits() -> None:
    card = studied_card(1, CardState.LEARNING, interval=10 * MINUTE)

    assert queued(card, new_card(2), studied_card(3), decks=[deck(1, new=0, reviews=0)]) == [1]


@pytest.mark.parametrize(
    ("state", "interval"),
    [
        (CardState.REVIEW, 5 * DAY),
        (CardState.LEARNING, DAY),
        (CardState.RELEARNING, 2 * DAY),
    ],
)
def test_day_cut_cards_with_intervals_in_days_are_due_all_day(
    state: CardState, interval: timedelta
) -> None:
    last = studied_card(1, state, due=TODAY.end - SECOND, interval=interval)
    tomorrow = studied_card(2, state, due=TODAY.end, interval=interval)

    assert queued(last, tomorrow, now=TODAY.start) == [1]


@pytest.mark.parametrize(
    ("zone", "first_minute"),
    [
        ("America/Santiago", "2026-04-04T07:10"),
        ("Europe/Madrid", "2026-10-24T02:10"),
        ("Australia/Adelaide", "2026-04-03T17:40"),
    ],
)
def test_dst_a_card_answered_on_a_day_of_25_hours_does_not_return_the_same_day(
    zone: str, first_minute: str
) -> None:
    answered = datetime.fromisoformat(first_minute).replace(tzinfo=UTC)
    day = logical_day(answered, ZoneInfo(zone), 4)
    card = studied_card(1, due=answered + DAY, interval=DAY)

    assert day.end - day.start == timedelta(hours=25)
    assert card.due < day.end
    assert queued(card, now=answered + MINUTE, day=day) == []
    assert queued(card, now=day.end, day=logical_day(day.end, ZoneInfo(zone), 4)) == [1]


def test_order_a_review_with_a_short_interval_is_still_scheduled_in_days() -> None:
    due = NOW + 2 * HOUR
    review = studied_card(1, due=due, interval=23 * HOUR)
    learning = studied_card(2, CardState.LEARNING, due=due, interval=23 * HOUR)
    result = queue_of([review, learning])

    assert numbers(result.due) == [1]
    assert numbers(result.cards) == [1]


def test_dst_a_card_answered_exactly_at_the_day_cut_counts_as_answered_today() -> None:
    zone = ZoneInfo("Europe/Madrid")
    day = logical_day(datetime(2026, 10, 24, 12, tzinfo=zone), zone, 4)
    at_the_cut = studied_card(1, due=day.start + DAY, interval=DAY)
    just_before = studied_card(2, due=day.start + DAY - SECOND, interval=DAY)

    assert at_the_cut.last_review == day.start
    assert at_the_cut.due < day.end
    assert queued(at_the_cut, just_before, now=day.start, day=day) == [2]


@pytest.mark.parametrize(
    ("zone", "noon"),
    [
        ("America/Santiago", "2026-09-05T16:00"),
        ("Europe/Madrid", "2026-03-28T11:00"),
        ("Australia/Lord_Howe", "2026-10-03T01:30"),
    ],
)
def test_dst_a_short_day_ends_at_the_local_start_hour(zone: str, noon: str) -> None:
    now = datetime.fromisoformat(noon).replace(tzinfo=UTC)
    day = logical_day(now, ZoneInfo(zone), 4)
    inside = studied_card(1, due=day.end - SECOND)
    outside = studied_card(2, due=day.start + DAY - SECOND)

    assert day.end - day.start < DAY
    assert queued(inside, outside, now=now, day=day) == [1]


def test_dst_moments_in_the_zone_of_the_user_are_compared_as_instants() -> None:
    zone = ZoneInfo("Europe/Madrid")
    now = datetime(2026, 10, 25, 2, 50, tzinfo=zone)
    due = datetime(2026, 10, 25, 2, 5, fold=1, tzinfo=zone)
    later = datetime(2026, 10, 25, 2, 15, fold=1, tzinfo=zone)
    cards = [
        studied_card(number, CardState.LEARNING, due=moment, interval=10 * MINUTE)
        for number, moment in ((1, due), (2, later))
    ]

    assert queued(*cards, now=now, day=logical_day(now, zone, 4)) == [1]


def test_dst_intervals_and_order_do_not_use_the_local_clock() -> None:
    zone = ZoneInfo("Europe/Madrid")
    earlier = datetime(2026, 10, 25, 2, 50, tzinfo=zone)
    later = datetime(2026, 10, 25, 2, 10, fold=1, tzinfo=zone)
    learned = datetime(2026, 3, 28, 12, tzinfo=zone)
    step = studied_card(3, CardState.LEARNING, due=learned + DAY)
    now = later.astimezone(UTC)
    cards = [studied_card(1, due=later), studied_card(2, due=earlier)]

    assert queued(*cards, now=now, day=logical_day(now, zone, 4)) == [2, 1]
    assert not replace(step, last_review=learned).is_scheduled_in_days


def test_buried_until_releases_the_card_on_that_logical_day() -> None:
    tomorrow = TODAY.date + DAY
    make: list[Callable[[int, date], AnyCard]] = [
        lambda number, until: new_card(number, buried_until=until),
        lambda number, until: studied_card(number, buried_until=until),
        lambda number, until: studied_card(
            number, CardState.LEARNING, interval=MINUTE, buried_until=until
        ),
    ]
    buried = [build(number, tomorrow) for number, build in enumerate(make)]
    released = [build(number + 10, TODAY.date) for number, build in enumerate(make)]

    assert sorted(queued(*buried, *released)) == [10, 11, 12]


def test_buried_until_follows_the_day_cut_and_not_midnight() -> None:
    zone = ZoneInfo("America/Santiago")
    cut = datetime(2026, 12, 24, 4, tzinfo=zone)
    card = new_card(1, buried_until=date(2026, 12, 24))

    before = cut - SECOND
    assert queued(card, now=before, day=logical_day(before, zone, 4)) == []
    assert queued(card, now=cut, day=logical_day(cut, zone, 4)) == [1]


def test_order_leaves_out_suspended_cards() -> None:
    assert (
        queued(
            new_card(1, suspended=True),
            studied_card(2, suspended=True),
            studied_card(3, CardState.LEARNING, interval=MINUTE, suspended=True),
        )
        == []
    )


def test_limits_keep_the_oldest_reviews_and_the_first_new_cards() -> None:
    result = queue_of(
        [
            *(studied_card(number, due=NOW - number * DAY) for number in range(5)),
            *(new_card(10 + number, position=9 - number) for number in range(5)),
        ],
        [deck(1, new=3, reviews=4, new_answered=1, reviews_answered=1)],
    )

    assert numbers(result.due) == [4, 3, 2]
    assert numbers(result.new) == [14, 13]


def test_limits_count_learning_between_days_as_reviews() -> None:
    cards = [
        studied_card(1, CardState.LEARNING, due=NOW - DAY, interval=DAY),
        studied_card(2, due=NOW),
    ]

    assert queued(*cards, decks=[deck(1, reviews=1)]) == [1]


def test_parent_capping_a_full_subdeck_leaves_room_for_its_siblings() -> None:
    decks = [deck(1, new=3), deck(2, 1, new=1), deck(3, 1, new=20)]
    cards = [
        *(new_card(number, position=number, in_deck=2) for number in range(3)),
        *(new_card(number, position=number, in_deck=3) for number in range(3, 9)),
    ]

    assert queued(*cards, decks=decks) == [0, 3, 4]


def test_parent_capping_applies_when_only_the_subdeck_is_studied() -> None:
    decks = [deck(1, new=4), deck(2, 1, new=20), deck(3, 1, new_answered=3)]
    cards = [new_card(number, position=number, in_deck=2) for number in range(5)]

    assert queued(*cards, decks=decks, selected=deck_id(2)) == [0]


def test_order_takes_only_the_deck_and_its_subdecks() -> None:
    decks = [deck(1), deck(2, 1), deck(3, 2), deck(4, 1)]
    cards = [new_card(number, position=number, in_deck=number) for number in range(1, 5)]

    assert queued(*cards, decks=decks, selected=deck_id(2)) == [2, 3]


@pytest.mark.parametrize("now", [TODAY.start - SECOND, TODAY.end])
def test_day_cut_refuses_a_moment_of_another_day(now: datetime) -> None:
    with pytest.raises(ValueError, match="day"):
        queued(now=now)


def test_day_cut_refuses_to_build_a_queue_without_time_zone() -> None:
    with pytest.raises(ValueError, match="now must have a time zone"):
        queued(now=NOW.replace(tzinfo=None))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"state": CardState.NEW}, "new"),
        ({"due": NOW.replace(tzinfo=None)}, "time zone"),
        ({"last_review": NOW.replace(tzinfo=None)}, "time zone"),
    ],
)
def test_order_refuses_cards_that_cannot_be_placed(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        replace(studied_card(1), **changes)


def is_candidate(card: AnyCard) -> bool:
    if card.suspended or (card.buried_until is not None and card.buried_until > TODAY.date):
        return False
    if isinstance(card, NewCard):
        return True
    if card.due - card.last_review < DAY:
        return card.due <= NOW + 20 * MINUTE
    return card.last_review < TODAY.start and card.due < TODAY.end


@settings(deadline=None, max_examples=400)
@given(collections(), st.sampled_from(NewReviewMix))
def test_parent_capping_no_deck_of_any_tree_exceeds_its_limit(
    collection: Collection, mix: NewReviewMix
) -> None:
    decks, cards, selected = collection
    result = queue_of(cards, decks, selected, mix=mix)
    parents = {item.deck_id: item.parent_id for item in decks}

    def lineage(start: UUID | None) -> list[UUID]:
        return [] if start is None else [start, *lineage(parents[start])]

    new = Counter(place for card in result.new for place in lineage(card.deck_id))
    due = Counter(place for card in result.due for place in lineage(card.deck_id))
    done_new: Counter[UUID] = Counter()
    done_reviews: Counter[UUID] = Counter()
    for item in decks:
        for place in lineage(item.deck_id):
            done_new[place] += item.new_answered
            done_reviews[place] += item.reviews_answered
    room_new = {
        item.deck_id: max(0, item.new_per_day - done_new[item.deck_id]) - new[item.deck_id]
        for item in decks
    }
    room_due = {
        item.deck_id: max(0, item.reviews_per_day - done_reviews[item.deck_id]) - due[item.deck_id]
        for item in decks
    }

    assert min(room_new.values()) >= 0
    assert min(room_due.values()) >= 0
    studied = [card for card in cards if selected in lineage(card.deck_id) and is_candidate(card)]
    for card in studied:
        if card not in result.cards:
            room = room_new if isinstance(card, NewCard) else room_due
            assert min(room[place] for place in lineage(card.deck_id)) == 0
    assert set(result.cards) <= set(studied)
    assert len(set(result.cards)) == len(result.cards)
    assert Counter(result.cards) == Counter(
        [*result.learning, *result.due, *result.new, *result.learning_ahead]
    )


@settings(deadline=None, max_examples=300)
@given(collections())
def test_limits_allowance_is_enough_to_fetch_the_candidates_of_each_deck(
    collection: Collection,
) -> None:
    decks, cards, selected = collection
    tree = DeckTree(decks)
    everything = queue_of(cards, decks, selected)
    fetched: list[AnyCard] = [*everything.learning, *everything.learning_ahead]
    for place in tree.subtree(selected):
        own = [card for card in cards if card.deck_id == place and is_candidate(card)]
        new = sorted(
            (card for card in own if isinstance(card, NewCard)),
            key=lambda card: (card.new_position, card.card_id),
        )
        due = sorted(
            (
                card
                for card in own
                if isinstance(card, StudiedCard) and card.due - card.last_review >= DAY
            ),
            key=lambda card: (card.due, card.card_id),
        )
        allowance = tree.allowance(place)
        fetched += [*new[: allowance.new], *due[: allowance.reviews]]

    assert queue_of(fetched, decks, selected) == everything


@settings(deadline=None, max_examples=300)
@given(collections(), st.sampled_from(NewReviewMix))
def test_order_of_the_rest_stays_the_same_after_each_answer(
    collection: Collection, mix: NewReviewMix
) -> None:
    decks, cards, selected = collection
    result = queue_of(cards, decks, selected, mix=mix)
    if not result.cards:
        return
    head = result.cards[0]
    column = None
    if head in result.new:
        column = "new_answered"
    elif head in result.due:
        column = "reviews_answered"
    after = [
        replace(item, **{column: getattr(item, column) + 1})
        if column and item.deck_id == head.deck_id
        else item
        for item in decks
    ]
    rest = queue_of([card for card in cards if card != head], after, selected, mix=mix)

    assert rest.cards == result.cards[1:]
