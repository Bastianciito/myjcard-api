from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import (
    DateTime,
    and_,
    cast,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.domain.scheduling import CardState
from app.infra.db.ltree import Ltree
from app.infra.db.study_models import CardRow, DeckPresetRow, DeckRow, ReviewLogRow
from app.infra.repositories.locks import lock_owner

ONE_DAY = timedelta(days=1)
IN_STEPS = (CardState.LEARNING.value, CardState.RELEARNING.value)


@dataclass(frozen=True, slots=True)
class DeckLimits:
    deck_id: UUID
    parent_id: UUID | None
    new_per_day: int
    reviews_per_day: int


@dataclass(frozen=True, slots=True)
class Waiting:
    new: int = 0
    learning: int = 0
    reviews: int = 0


@dataclass(frozen=True, slots=True)
class Window:
    today: date
    day_start: datetime
    day_end: datetime
    learning_until: datetime


@dataclass(frozen=True, slots=True)
class Answered:
    new: int = 0
    reviews: int = 0


def in_study(window: Window) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    return (
        ~CardRow.suspended,
        or_(CardRow.buried_until.is_(None), CardRow.buried_until <= window.today),
    )


def learning_due(window: Window) -> ColumnElement[bool]:
    interval = CardRow.due - CardRow.last_review
    return and_(
        CardRow.state.in_(IN_STEPS),
        interval < ONE_DAY,
        CardRow.due <= window.learning_until,
    )


def review_due(window: Window) -> ColumnElement[bool]:
    interval = CardRow.due - CardRow.last_review
    in_days = or_(
        CardRow.state == CardState.REVIEW.value,
        and_(CardRow.state.in_(IN_STEPS), interval >= ONE_DAY),
    )
    return and_(in_days, CardRow.due < window.day_end, CardRow.last_review < window.day_start)


class Decks:
    def __init__(self, session: AsyncSession, user_id: UUID) -> None:
        self._session = session
        self._user_id = user_id

    async def lock_tree(self) -> None:
        await lock_owner(self._session, self._user_id)

    async def get(self, deck_id: UUID, *, lock: bool = False) -> DeckRow | None:
        query = select(DeckRow).where(DeckRow.id == deck_id, DeckRow.user_id == self._user_id)
        if lock:
            query = query.with_for_update(key_share=True)
        return await self._session.scalar(query)

    async def child(self, parent_id: UUID | None, name: str) -> DeckRow | None:
        query = select(DeckRow).where(
            DeckRow.user_id == self._user_id,
            DeckRow.parent_id == parent_id,
            DeckRow.name == name,
        )
        return await self._session.scalar(query)

    async def page(self, after: UUID | None, size: int) -> Sequence[DeckRow]:
        query = select(DeckRow).where(DeckRow.user_id == self._user_id)
        if after is not None:
            query = query.where(DeckRow.id > after)
        return (await self._session.scalars(query.order_by(DeckRow.id).limit(size))).all()

    async def count(self) -> int:
        query = select(func.count()).where(DeckRow.user_id == self._user_id)
        return (await self._session.scalars(query)).one()

    async def new_id(self) -> UUID:
        new_id: UUID = (await self._session.scalars(select(func.uuidv7()))).one()
        return new_id

    async def add(
        self,
        deck_id: UUID,
        *,
        name: str,
        parent_id: UUID | None,
        preset_id: UUID,
        path: str,
    ) -> DeckRow:
        query = (
            insert(DeckRow)
            .values(
                id=deck_id,
                user_id=self._user_id,
                name=name,
                parent_id=parent_id,
                preset_id=preset_id,
                path=path,
            )
            .returning(DeckRow)
        )
        return (await self._session.scalars(query)).one()

    async def height(self, path: str) -> int:
        query = select(func.max(func.nlevel(DeckRow.path)) - func.nlevel(_as_path(path))).where(
            DeckRow.user_id == self._user_id, _below(path)
        )
        height: int = (await self._session.scalars(query)).one()
        return height

    async def move_below(self, old_path: str, new_path: str) -> None:
        moved = _as_path(new_path).op("||")(
            func.subpath(DeckRow.path, func.nlevel(_as_path(old_path)))
        )
        await self._session.execute(
            update(DeckRow)
            .where(
                DeckRow.user_id == self._user_id,
                _below(old_path),
                DeckRow.path != _as_path(old_path),
            )
            .values(path=moved)
            .execution_options(synchronize_session=False)
        )

    async def delete(self, deck_id: UUID) -> None:
        await self._session.execute(
            delete(DeckRow).where(DeckRow.id == deck_id, DeckRow.user_id == self._user_id)
        )

    async def limits(self) -> Sequence[DeckLimits]:
        query = (
            select(
                DeckRow.id,
                DeckRow.parent_id,
                DeckPresetRow.options["new_per_day"].as_integer(),
                DeckPresetRow.options["reviews_per_day"].as_integer(),
            )
            .join(DeckPresetRow, DeckPresetRow.id == DeckRow.preset_id)
            .where(DeckRow.user_id == self._user_id)
        )
        return [DeckLimits(*row) for row in await self._session.execute(query)]

    async def answered(self, start: datetime, end: datetime) -> dict[UUID, Answered]:
        snapshot = ReviewLogRow.snapshot_before
        due = cast(snapshot["due"].astext, DateTime(timezone=True))
        last_review = cast(snapshot["last_review"].astext, DateTime(timezone=True))
        was_review = or_(
            ReviewLogRow.state_before == CardState.REVIEW.value,
            ReviewLogRow.state_before.in_(IN_STEPS) & (due - last_review >= ONE_DAY),
        )
        query = (
            select(
                CardRow.deck_id,
                func.count().filter(ReviewLogRow.state_before == CardState.NEW.value),
                func.count().filter(was_review),
            )
            .join(CardRow, CardRow.id == ReviewLogRow.card_id)
            .where(
                ReviewLogRow.user_id == self._user_id,
                ReviewLogRow.reviewed_at >= start,
                ReviewLogRow.reviewed_at < end,
                ReviewLogRow.undone_at.is_(None),
            )
            .group_by(CardRow.deck_id)
        )
        rows = await self._session.execute(query)
        return {deck_id: Answered(new, reviews) for deck_id, new, reviews in rows}

    async def waiting(self, deck_ids: Sequence[UUID], window: Window) -> dict[UUID, Waiting]:
        query = (
            select(
                CardRow.deck_id,
                func.count().filter(CardRow.state == CardState.NEW.value),
                func.count().filter(learning_due(window)),
                func.count().filter(review_due(window)),
            )
            .where(
                CardRow.deck_id.in_(deck_ids),
                *in_study(window),
            )
            .group_by(CardRow.deck_id)
        )
        rows = await self._session.execute(query)
        return {deck_id: Waiting(*counts) for deck_id, *counts in rows}


def subtree(user_id: UUID, path: str) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    return DeckRow.user_id == user_id, _below(path)


def _as_path(path: str) -> ColumnElement[str]:
    return cast(literal(path), Ltree())


def _below(path: str) -> ColumnElement[bool]:
    return DeckRow.path.op("<@", is_comparison=True)(_as_path(path))
