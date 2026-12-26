from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True, kw_only=True)
class StudyDeck:
    deck_id: UUID
    parent_id: UUID | None
    new_per_day: int
    reviews_per_day: int
    new_answered: int = 0
    reviews_answered: int = 0

    def __post_init__(self) -> None:
        amounts = (
            self.new_per_day,
            self.reviews_per_day,
            self.new_answered,
            self.reviews_answered,
        )
        if min(amounts) < 0:
            raise ValueError("limits and answers must not be negative")


@dataclass(frozen=True, slots=True, kw_only=True)
class CardCounts:
    new: int
    reviews: int


class DeckTree:
    def __init__(self, decks: Iterable[StudyDeck]) -> None:
        self._decks: dict[UUID, StudyDeck] = {}
        for deck in decks:
            if deck.deck_id in self._decks:
                raise ValueError("a deck is given twice")
            self._decks[deck.deck_id] = deck
        self._lineages = {deck_id: self._find_lineage(deck_id) for deck_id in self._decks}
        new_answered: Counter[UUID] = Counter()
        reviews_answered: Counter[UUID] = Counter()
        for deck_id, deck in self._decks.items():
            for ancestor in self._lineages[deck_id]:
                new_answered[ancestor] += deck.new_answered
                reviews_answered[ancestor] += deck.reviews_answered
        self._answered = {
            deck_id: CardCounts(new=new_answered[deck_id], reviews=reviews_answered[deck_id])
            for deck_id in self._decks
        }
        self.left = {
            deck_id: CardCounts(
                new=max(0, deck.new_per_day - new_answered[deck_id]),
                reviews=max(0, deck.reviews_per_day - reviews_answered[deck_id]),
            )
            for deck_id, deck in self._decks.items()
        }

    def lineage(self, deck_id: UUID) -> tuple[UUID, ...]:
        return self._lineages[deck_id]

    def subtree(self, deck_id: UUID) -> frozenset[UUID]:
        return frozenset(below for below, lineage in self._lineages.items() if deck_id in lineage)

    def answered(self, deck_id: UUID) -> CardCounts:
        return self._answered[deck_id]

    def allowance(self, deck_id: UUID) -> CardCounts:
        lineage = [self.left[ancestor] for ancestor in self._lineages[deck_id]]
        return CardCounts(
            new=min(counts.new for counts in lineage),
            reviews=min(counts.reviews for counts in lineage),
        )

    def decks(self) -> tuple[UUID, ...]:
        return tuple(self._decks)

    def capped_count(
        self,
        deck_id: UUID,
        available: Mapping[UUID, int],
        limit: Callable[[CardCounts], int],
    ) -> int:
        taken = self._taken(self.subtree(deck_id), available, limit)
        return self._under_parents(deck_id, taken, limit)

    def capped_counts(
        self, available: Mapping[UUID, int], limit: Callable[[CardCounts], int]
    ) -> dict[UUID, int]:
        taken = self._taken(self._decks, available, limit)
        return {deck_id: self._under_parents(deck_id, taken, limit) for deck_id in self._decks}

    def _taken(
        self,
        deck_ids: Iterable[UUID],
        available: Mapping[UUID, int],
        limit: Callable[[CardCounts], int],
    ) -> Counter[UUID]:
        deepest_first = sorted(
            deck_ids, key=lambda deck_id: len(self._lineages[deck_id]), reverse=True
        )
        taken: Counter[UUID] = Counter()
        for current in deepest_first:
            own = taken[current] + available.get(current, 0)
            taken[current] = min(own, limit(self.left[current]))
            parent = self._decks[current].parent_id
            if parent is not None:
                taken[parent] += taken[current]
        return taken

    def _under_parents(
        self,
        deck_id: UUID,
        taken: Counter[UUID],
        limit: Callable[[CardCounts], int],
    ) -> int:
        return min(taken[deck_id], *(limit(self.left[above]) for above in self.lineage(deck_id)))

    def _find_lineage(self, deck_id: UUID) -> tuple[UUID, ...]:
        lineage: dict[UUID, None] = {}
        current: UUID | None = deck_id
        while current is not None:
            if current in lineage:
                raise ValueError("the decks form a cycle")
            if current not in self._decks:
                raise ValueError("the parent of a deck is missing")
            lineage[current] = None
            current = self._decks[current].parent_id
        return tuple(lineage)
