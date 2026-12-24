from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from app.domain.queue.cards import NewCard, QueueCard, StudiedCard
from app.domain.queue.limits import CardCounts, DeckTree
from app.domain.queue.logical_day import LogicalDay

LEARN_AHEAD = timedelta(minutes=20)


class NewReviewMix(StrEnum):
    MIX = "mix"
    REVIEWS_FIRST = "reviews_first"
    NEW_FIRST = "new_first"


@dataclass(frozen=True, slots=True, kw_only=True)
class StudyQueue:
    learning: tuple[StudiedCard, ...]
    due: tuple[StudiedCard, ...]
    new: tuple[NewCard, ...]
    learning_ahead: tuple[StudiedCard, ...]
    cards: tuple[QueueCard, ...]

    @property
    def learning_count(self) -> int:
        return len(self.learning) + len(self.learning_ahead)


def build_queue(  # noqa: PLR0913
    candidates: Iterable[NewCard | StudiedCard],
    *,
    tree: DeckTree,
    deck_id: UUID,
    now: datetime,
    day: LogicalDay,
    new_review_mix: NewReviewMix,
) -> StudyQueue:
    if now.utcoffset() is None:
        raise ValueError("now must have a time zone")
    moment = now.astimezone(UTC)
    if not day.start <= moment < day.end:
        raise ValueError("now must be inside the logical day")
    decks = tree.subtree(deck_id)
    available = [
        card for card in candidates if card.deck_id in decks and not card.is_set_aside(day.date)
    ]
    studied = sorted(
        (card for card in available if isinstance(card, StudiedCard)),
        key=lambda card: (card.due, card.card_id),
    )
    unseen = sorted(
        (card for card in available if isinstance(card, NewCard)),
        key=lambda card: (card.new_position, card.card_id),
    )
    in_steps = [card for card in studied if not card.is_scheduled_in_days]
    learning = tuple(card for card in in_steps if card.due <= moment)
    learning_ahead = tuple(card for card in in_steps if moment < card.due <= moment + LEARN_AHEAD)
    due_today = [
        card
        for card in studied
        if card.is_scheduled_in_days and card.due < day.end and card.last_review < day.start
    ]
    due = within_limits(due_today, tree, lambda counts: counts.reviews)
    new = within_limits(unseen, tree, lambda counts: counts.new)
    mixed = mix_cards(due, new, tree.answered(deck_id), new_review_mix)
    return StudyQueue(
        learning=learning,
        due=due,
        new=new,
        learning_ahead=learning_ahead,
        cards=(*learning, *mixed, *learning_ahead),
    )


def within_limits[Card: QueueCard](
    cards: Iterable[Card], tree: DeckTree, limit: Callable[[CardCounts], int]
) -> tuple[Card, ...]:
    left = {deck_id: limit(counts) for deck_id, counts in tree.left.items()}
    taken: list[Card] = []
    for card in cards:
        lineage = tree.lineage(card.deck_id)
        if all(left[deck_id] > 0 for deck_id in lineage):
            taken.append(card)
            for deck_id in lineage:
                left[deck_id] -= 1
    return tuple(taken)


def mix_cards(
    due: Sequence[StudiedCard],
    new: Sequence[NewCard],
    answered: CardCounts,
    new_review_mix: NewReviewMix,
) -> list[QueueCard]:
    if new_review_mix is NewReviewMix.REVIEWS_FIRST:
        return [*due, *new]
    if new_review_mix is NewReviewMix.NEW_FIRST:
        return [*new, *due]
    all_reviews = answered.reviews + len(due)
    all_new = answered.new + len(new)
    places: list[tuple[int, QueueCard]] = [
        *(((2 * n + 1) * all_new, card) for n, card in enumerate(due, answered.reviews)),
        *(((2 * n + 1) * all_reviews, card) for n, card in enumerate(new, answered.new)),
    ]
    return [card for _, card in sorted(places, key=lambda place: place[0])]
