from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.queue import LEARN_AHEAD, DeckTree, LogicalDay, StudyDeck, logical_day
from app.domain.refusals import Precondition, Refusal, conflict, invalid, not_found
from app.domain.text_rules import MAX_DECK_DEPTH
from app.infra.db.study_models import DeckRow
from app.infra.repositories.decks import Answered, Decks, Waiting, Window
from app.infra.repositories.presets import Presets
from app.services.clock import Clock
from app.services.presets import preset_not_found
from app.services.refusing import refusing

MAX_DECKS = 1000

logger = structlog.get_logger()

NAME_TAKEN = {
    "uq_decks_user_id_parent_id_name": lambda: conflict(
        "deck_name_taken", "A deck next to this one has this name."
    ),
}
NOT_EMPTY = {
    "fk_cards_deck_id_decks": lambda: conflict(
        "deck_not_empty", "The deck or one of its subdecks has cards."
    ),
}


def deck_not_found() -> Refusal:
    return not_found("deck_not_found", "There is no deck with this id.")


def _too_deep() -> Refusal:
    return invalid("deck_too_deep", f"Decks have at most {MAX_DECK_DEPTH} levels.")


@dataclass(frozen=True, slots=True)
class Deck:
    id: UUID
    name: str
    parent_id: UUID | None
    preset_id: UUID
    version: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class DeckCounts:
    new: int
    learning: int
    review: int


@dataclass(frozen=True, slots=True, kw_only=True)
class DeckChanges:
    name: str | None
    moves: bool
    parent_id: UUID | None
    preset_id: UUID | None


@dataclass(frozen=True, slots=True)
class StudyClock:
    timezone: str
    day_start_hour: int

    def day(self, now: datetime) -> LogicalDay:
        return logical_day(now, ZoneInfo(self.timezone), self.day_start_hour)


@dataclass(frozen=True, slots=True)
class Today:
    tree: DeckTree
    day: LogicalDay
    window: Window


async def today_of(decks: Decks, study: StudyClock, now: datetime) -> Today:
    day = study.day(now)
    answered = await decks.answered(day.start, day.end)
    tree = DeckTree(
        StudyDeck(
            deck_id=deck.deck_id,
            parent_id=deck.parent_id,
            new_per_day=deck.new_per_day,
            reviews_per_day=deck.reviews_per_day,
            new_answered=answered.get(deck.deck_id, Answered()).new,
            reviews_answered=answered.get(deck.deck_id, Answered()).reviews,
        )
        for deck in await decks.limits()
    )
    return Today(tree, day, Window(day.date, day.start, day.end, now + LEARN_AHEAD))


async def counts_of(decks: Decks, today: Today, deck_id: UUID) -> DeckCounts:
    waiting = await decks.waiting(list(today.tree.subtree(deck_id)), today.window)
    return _capped(today.tree, deck_id, waiting)


def _described(row: DeckRow) -> Deck:
    return Deck(row.id, row.name, row.parent_id, row.preset_id, row.version, row.created_at)


def _levels(path: str) -> list[str]:
    return path.split(".")


@dataclass(frozen=True, slots=True)
class DeckService:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock

    async def page(self, user_id: UUID, after: UUID | None, size: int) -> list[Deck]:
        async with self.sessions() as session:
            return [_described(row) for row in await Decks(session, user_id).page(after, size)]

    async def named(self, user_id: UUID, names: Sequence[str]) -> Deck | None:
        async with self.sessions() as session:
            decks = Decks(session, user_id)
            found: DeckRow | None = None
            for name in names:
                found = await decks.child(None if found is None else found.id, name)
                if found is None:
                    return None
        return None if found is None else _described(found)

    async def get(self, user_id: UUID, deck_id: UUID) -> Deck:
        async with self.sessions() as session:
            return _described(await self._owned(Decks(session, user_id), deck_id))

    async def counts(self, user_id: UUID, deck_id: UUID, study: StudyClock) -> DeckCounts:
        async with self.sessions() as session:
            decks = Decks(session, user_id)
            await self._owned(decks, deck_id)
            now = self.clock()
            today = await today_of(decks, study, now)
            return await counts_of(decks, today, deck_id)

    async def all_counts(self, user_id: UUID, study: StudyClock) -> list[tuple[UUID, DeckCounts]]:
        async with self.sessions() as session:
            decks = Decks(session, user_id)
            today = await today_of(decks, study, self.clock())
            waiting = await decks.waiting(today.tree.decks(), today.window)
        return sorted(_all_capped(today.tree, waiting).items())

    async def create(
        self, user_id: UUID, name: str, parent_id: UUID | None, preset_id: UUID | None
    ) -> Deck:
        with refusing(NAME_TAKEN):
            async with self.sessions.begin() as session:
                decks = Decks(session, user_id)
                await decks.lock_tree()
                if await decks.count() >= MAX_DECKS:
                    raise invalid("deck_limit_reached", f"A user has at most {MAX_DECKS} decks.")
                parent = None if parent_id is None else await self._owned(decks, parent_id)
                if parent is not None and len(_levels(parent.path)) >= MAX_DECK_DEPTH:
                    raise _too_deep()
                chosen = await self._preset_for(Presets(session, user_id), preset_id, parent)
                deck_id = await decks.new_id()
                row = await decks.add(
                    deck_id,
                    name=name,
                    parent_id=parent_id,
                    preset_id=chosen,
                    path=deck_id.hex if parent is None else f"{parent.path}.{deck_id.hex}",
                )
        logger.info("deck.created")
        return _described(row)

    async def change(
        self, user_id: UUID, deck_id: UUID, expected: Precondition, changes: DeckChanges
    ) -> Deck:
        with refusing(NAME_TAKEN):
            async with self.sessions.begin() as session:
                decks = Decks(session, user_id)
                await decks.lock_tree()
                row = await self._owned(decks, deck_id)
                expected.check(row.version)
                if changes.preset_id is not None:
                    presets = Presets(session, user_id)
                    row.preset_id = await self._preset_for(presets, changes.preset_id, None)
                if changes.moves and changes.parent_id != row.parent_id:
                    await self._move(decks, row, changes.parent_id)
                if changes.name is not None:
                    row.name = changes.name
                row.version += 1
        logger.info("deck.changed")
        return _described(row)

    async def delete(self, user_id: UUID, deck_id: UUID) -> None:
        with refusing(NOT_EMPTY):
            async with self.sessions.begin() as session:
                decks = Decks(session, user_id)
                await decks.lock_tree()
                await self._owned(decks, deck_id)
                await decks.delete(deck_id)
        logger.info("deck.deleted")

    async def _owned(self, decks: Decks, deck_id: UUID) -> DeckRow:
        row = await decks.get(deck_id)
        if row is None:
            raise deck_not_found()
        return row

    async def _preset_for(
        self, presets: Presets, preset_id: UUID | None, parent: DeckRow | None
    ) -> UUID:
        if preset_id is None:
            return await presets.default_id() if parent is None else parent.preset_id
        if await presets.get(preset_id) is None:
            raise preset_not_found()
        return preset_id

    async def _move(self, decks: Decks, row: DeckRow, parent_id: UUID | None) -> None:
        parent = None if parent_id is None else await self._owned(decks, parent_id)
        above = [] if parent is None else _levels(parent.path)
        if row.id.hex in above:
            raise invalid("deck_cycle", "A deck cannot go inside itself or its subdecks.")
        if len(above) + 1 + await decks.height(row.path) > MAX_DECK_DEPTH:
            raise _too_deep()
        old_path, new_path = row.path, ".".join([*above, row.id.hex])
        await decks.move_below(old_path, new_path)
        row.parent_id = parent_id
        row.path = new_path


def _capped(tree: DeckTree, deck_id: UUID, waiting: dict[UUID, Waiting]) -> DeckCounts:
    new = {deck: counts.new for deck, counts in waiting.items()}
    reviews = {deck: counts.reviews for deck, counts in waiting.items()}
    return DeckCounts(
        new=tree.capped_count(deck_id, new, lambda left: left.new),
        learning=sum(counts.learning for counts in waiting.values()),
        review=tree.capped_count(deck_id, reviews, lambda left: left.reviews),
    )


def _all_capped(tree: DeckTree, waiting: dict[UUID, Waiting]) -> dict[UUID, DeckCounts]:
    new = tree.capped_counts(
        {deck: counts.new for deck, counts in waiting.items()}, lambda left: left.new
    )
    reviews = tree.capped_counts(
        {deck: counts.reviews for deck, counts in waiting.items()}, lambda left: left.reviews
    )
    learning: Counter[UUID] = Counter()
    for deck, counts in waiting.items():
        for above in tree.lineage(deck):
            learning[above] += counts.learning
    return {
        deck: DeckCounts(new=new[deck], learning=learning[deck], review=reviews[deck])
        for deck in tree.decks()
    }
