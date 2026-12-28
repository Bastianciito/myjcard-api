from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Integer, Uuid, column, insert, select, true, values
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.domain.scheduling import CardState
from app.infra.db.study_models import (
    CardRow,
    DeckPresetRow,
    DeckRow,
    FsrsParamSetRow,
    NoteRow,
    NoteTypeRow,
    ReviewLogRow,
)
from app.infra.repositories.decks import Window, in_study, learning_due, review_due


@dataclass(frozen=True, slots=True)
class Candidate:
    card_id: UUID
    deck_id: UUID
    state: int
    due: datetime | None
    last_review: datetime | None
    new_position: int


@dataclass(frozen=True, slots=True)
class DeckSettings:
    options: dict[str, Any]
    desired_retention: float
    fsrs_params: list[float] | None


CANDIDATE = (
    CardRow.id,
    CardRow.deck_id,
    CardRow.state,
    CardRow.due,
    CardRow.last_review,
    CardRow.new_position,
)


class Study:
    def __init__(self, session: AsyncSession, user_id: UUID) -> None:
        self._session = session
        self._user_id = user_id

    async def settings(self, deck_ids: Sequence[UUID]) -> dict[UUID, DeckSettings]:
        query = (
            select(
                DeckRow.id,
                DeckPresetRow.options,
                DeckPresetRow.desired_retention,
                FsrsParamSetRow.parameters,
            )
            .join(DeckPresetRow, DeckPresetRow.id == DeckRow.preset_id)
            .outerjoin(
                FsrsParamSetRow,
                (FsrsParamSetRow.id == DeckPresetRow.active_param_set_id)
                & (FsrsParamSetRow.preset_id == DeckPresetRow.id),
            )
            .where(DeckRow.id.in_(deck_ids), DeckRow.user_id == self._user_id)
        )
        return {
            deck_id: DeckSettings(options, retention, parameters)
            for deck_id, options, retention, parameters in await self._session.execute(query)
        }

    async def learning(
        self,
        deck_ids: Sequence[UUID],
        window: Window,
        when: ColumnElement[bool],
        size: int,
    ) -> list[Candidate]:
        query = (
            select(*CANDIDATE)
            .where(CardRow.deck_id.in_(deck_ids), *in_study(window), learning_due(window), when)
            .order_by(CardRow.due, CardRow.id)
            .limit(size)
        )
        return [Candidate(*row) for row in await self._session.execute(query)]

    async def due(self, sizes: dict[UUID, int], window: Window) -> list[Candidate]:
        return await self._first_of_each_deck(
            sizes, (*in_study(window), review_due(window)), CardRow.due
        )

    async def new(self, sizes: dict[UUID, int], window: Window) -> list[Candidate]:
        return await self._first_of_each_deck(
            sizes,
            (*in_study(window), CardRow.state == CardState.NEW.value),
            CardRow.new_position,
        )

    async def _first_of_each_deck(
        self,
        sizes: dict[UUID, int],
        conditions: tuple[ColumnElement[bool], ...],
        order: Any,
    ) -> list[Candidate]:
        wanted = [(deck_id, size) for deck_id, size in sizes.items() if size > 0]
        if not wanted:
            return []
        decks = values(column("deck_id", Uuid()), column("size", Integer()), name="wanted").data(
            wanted
        )
        first = (
            select(*CANDIDATE)
            .where(CardRow.deck_id == decks.c.deck_id, *conditions)
            .order_by(order, CardRow.id)
            .limit(decks.c.size)
            .lateral("first_cards")
        )
        query = select(first).select_from(decks.join(first, true()))
        return [Candidate(*row) for row in await self._session.execute(query)]

    async def cards_to_show(
        self, card_ids: Sequence[UUID]
    ) -> list[tuple[CardRow, NoteRow, NoteTypeRow]]:
        query = (
            select(CardRow, NoteRow, NoteTypeRow)
            .join(NoteRow, NoteRow.id == CardRow.note_id)
            .join(NoteTypeRow, NoteTypeRow.id == NoteRow.note_type_id)
            .where(CardRow.id.in_(card_ids), NoteRow.user_id == self._user_id)
        )
        rows = await self._session.execute(query)
        return [(card, note, note_type) for card, note, note_type in rows]

    async def note_of(self, card_id: UUID) -> UUID | None:
        query = (
            select(NoteRow.id)
            .join(CardRow, CardRow.note_id == NoteRow.id)
            .where(CardRow.id == card_id, NoteRow.user_id == self._user_id)
        )
        return await self._session.scalar(query)

    async def hold_note(self, note_id: UUID) -> NoteRow | None:
        query = (
            select(NoteRow)
            .where(NoteRow.id == note_id, NoteRow.user_id == self._user_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        return await self._session.scalar(query)

    async def hold_cards(self, note_id: UUID) -> dict[UUID, CardRow]:
        query = (
            select(CardRow)
            .where(CardRow.note_id == note_id)
            .order_by(CardRow.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return {card.id: card for card in await self._session.scalars(query)}

    async def answer_of(
        self, client_review_id: UUID
    ) -> tuple[ReviewLogRow, UUID, date | None] | None:
        query = (
            select(ReviewLogRow, CardRow.note_id, CardRow.buried_until)
            .join(CardRow, CardRow.id == ReviewLogRow.card_id)
            .where(
                ReviewLogRow.user_id == self._user_id,
                ReviewLogRow.client_review_id == client_review_id,
            )
        )
        found = (await self._session.execute(query)).one_or_none()
        return None if found is None else (found[0], found[1], found[2])

    async def last_undoable(
        self, start: datetime, end: datetime
    ) -> tuple[ReviewLogRow, UUID] | None:
        query = (
            select(ReviewLogRow, CardRow.note_id)
            .join(CardRow, CardRow.id == ReviewLogRow.card_id)
            .where(
                ReviewLogRow.user_id == self._user_id,
                ReviewLogRow.reviewed_at >= start,
                ReviewLogRow.reviewed_at < end,
                ReviewLogRow.undone_at.is_(None),
                CardRow.last_review == ReviewLogRow.reviewed_at,
            )
            .order_by(ReviewLogRow.reviewed_at.desc(), ReviewLogRow.id.desc())
            .limit(1)
        )
        found = (await self._session.execute(query)).one_or_none()
        return None if found is None else (found[0], found[1])

    async def add_log(self, log: dict[str, object]) -> None:
        await self._session.execute(insert(ReviewLogRow).values(user_id=self._user_id, **log))
