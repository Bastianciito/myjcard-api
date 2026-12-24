from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from app.domain.queue import NewCard, StudiedCard, StudyDeck, logical_day
from app.domain.scheduling import CardState
from hypothesis import strategies as st

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
TODAY = logical_day(NOW, UTC, 4)
type AnyCard = NewCard | StudiedCard

MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)


def deck_id(number: int) -> UUID:
    return UUID(int=number)


def card_id(number: int) -> UUID:
    return UUID(int=1_000 + number)


def deck(
    number: int,
    parent: int | None = None,
    *,
    new: int = 20,
    reviews: int = 200,
    new_answered: int = 0,
    reviews_answered: int = 0,
) -> StudyDeck:
    return StudyDeck(
        deck_id=deck_id(number),
        parent_id=None if parent is None else deck_id(parent),
        new_per_day=new,
        reviews_per_day=reviews,
        new_answered=new_answered,
        reviews_answered=reviews_answered,
    )


def new_card(
    number: int,
    position: int = 0,
    in_deck: int = 1,
    *,
    suspended: bool = False,
    buried_until: date | None = None,
) -> NewCard:
    return NewCard(
        card_id=card_id(number),
        deck_id=deck_id(in_deck),
        new_position=position,
        suspended=suspended,
        buried_until=buried_until,
    )


def studied_card(
    number: int,
    state: CardState = CardState.REVIEW,
    in_deck: int = 1,
    *,
    due: datetime = NOW,
    interval: timedelta = 10 * DAY,
    suspended: bool = False,
    buried_until: date | None = None,
) -> StudiedCard:
    return StudiedCard(
        card_id=card_id(number),
        deck_id=deck_id(in_deck),
        state=state,
        due=due,
        last_review=due - interval,
        suspended=suspended,
        buried_until=buried_until,
    )


@st.composite
def forests(draw: st.DrawFn) -> list[StudyDeck]:
    size = draw(st.integers(1, 12))
    limits = st.integers(0, 6)
    decks = [
        deck(
            number,
            draw(st.none() | st.integers(0, number - 1)) if number else None,
            new=draw(limits),
            reviews=draw(limits),
            new_answered=draw(st.integers(0, 3)),
            reviews_answered=draw(st.integers(0, 3)),
        )
        for number in range(size)
    ]
    return draw(st.permutations(decks))


@st.composite
def cards_in(draw: st.DrawFn, decks: Sequence[StudyDeck]) -> list[AnyCard]:
    size = draw(st.integers(0, 40))
    places = st.integers(0, len(decks) - 1)
    offsets = st.timedeltas(min_value=-3 * DAY, max_value=DAY)
    marks = st.sampled_from([None, None, None, TODAY.date, TODAY.date + DAY])
    cards: list[AnyCard] = []
    for number in range(size):
        state = draw(st.sampled_from(CardState))
        suspended = draw(st.sampled_from([False, False, False, True]))
        buried_until = draw(marks)
        if state is CardState.NEW:
            cards.append(
                new_card(
                    number,
                    draw(st.integers(0, 9)),
                    draw(places),
                    suspended=suspended,
                    buried_until=buried_until,
                )
            )
            continue
        steps = [DAY, 9 * DAY] if state is CardState.REVIEW else [10 * MINUTE, DAY]
        cards.append(
            studied_card(
                number,
                state,
                draw(places),
                due=NOW + draw(offsets),
                interval=draw(st.sampled_from(steps)),
                suspended=suspended,
                buried_until=buried_until,
            )
        )
    return cards


@st.composite
def collections(draw: st.DrawFn) -> tuple[list[StudyDeck], list[AnyCard], UUID]:
    decks = draw(forests())
    cards = draw(cards_in(decks))
    return decks, cards, draw(st.sampled_from(decks)).deck_id
