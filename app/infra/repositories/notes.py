from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer
from sqlalchemy.sql.elements import ColumnElement

from app.domain.scheduling import CardState
from app.infra.db.study_models import CardRow, NoteRow, NoteTypeTemplateRow


class Notes:
    def __init__(self, session: AsyncSession, user_id: UUID) -> None:
        self._session = session
        self._user_id = user_id

    async def get(self, note_id: UUID, *, lock: bool = False) -> NoteRow | None:
        query = select(NoteRow).where(NoteRow.id == note_id, NoteRow.user_id == self._user_id)
        if lock:
            query = query.with_for_update()
        return await self._session.scalar(query.execution_options(populate_existing=True))

    async def add(self, values: dict[str, object]) -> NoteRow:
        query = insert(NoteRow).values(user_id=self._user_id, **values).returning(NoteRow)
        return (await self._session.scalars(query)).one()

    async def delete(self, note_id: UUID) -> bool:
        query = (
            delete(NoteRow)
            .where(NoteRow.id == note_id, NoteRow.user_id == self._user_id)
            .returning(NoteRow.id)
        )
        return await self._session.scalar(query) is not None

    async def matching(
        self, conditions: Sequence[ColumnElement[bool]], after: UUID | None, size: int
    ) -> Sequence[NoteRow]:
        query = (
            select(NoteRow)
            .where(NoteRow.user_id == self._user_id, *conditions)
            .options(defer(NoteRow.fields, raiseload=True))
        )
        if after is not None:
            query = query.where(NoteRow.id > after)
        return (await self._session.scalars(query.order_by(NoteRow.id).limit(size))).all()


class Cards:
    def __init__(self, session: AsyncSession, user_id: UUID) -> None:
        self._session = session
        self._user_id = user_id

    async def get(self, card_id: UUID, *, lock: bool = False) -> CardRow | None:
        query = (
            select(CardRow)
            .join(NoteRow, NoteRow.id == CardRow.note_id)
            .where(CardRow.id == card_id, NoteRow.user_id == self._user_id)
        )
        if lock:
            query = query.with_for_update(of=CardRow)
        return await self._session.scalar(query)

    async def of_note(self, note_id: UUID) -> Sequence[CardRow]:
        query = (
            select(CardRow)
            .join(NoteRow, NoteRow.id == CardRow.note_id)
            .join(NoteTypeTemplateRow, NoteTypeTemplateRow.id == CardRow.template_id)
            .where(CardRow.note_id == note_id, NoteRow.user_id == self._user_id)
            .order_by(NoteTypeTemplateRow.ord, CardRow.ord)
        )
        return (await self._session.scalars(query)).all()

    async def next_position(self, deck_id: UUID) -> int:
        query = select(func.coalesce(func.max(CardRow.new_position), 0) + 1).where(
            CardRow.deck_id == deck_id, CardRow.state == CardState.NEW.value
        )
        return int((await self._session.scalars(query)).one())

    async def any_in(self, deck_id: UUID) -> bool:
        query = (
            select(CardRow.id)
            .join(NoteRow, NoteRow.id == CardRow.note_id)
            .where(CardRow.deck_id == deck_id, NoteRow.user_id == self._user_id)
            .limit(1)
        )
        return await self._session.scalar(query) is not None

    async def delete(self, note_id: UUID, card_ids: Sequence[UUID]) -> None:
        owned = select(NoteRow.id).where(NoteRow.id == note_id, NoteRow.user_id == self._user_id)
        await self._session.execute(
            delete(CardRow).where(CardRow.id.in_(card_ids), CardRow.note_id.in_(owned))
        )

    async def add(self, rows: list[dict[str, object]]) -> None:
        await self._session.execute(insert(CardRow), rows)
