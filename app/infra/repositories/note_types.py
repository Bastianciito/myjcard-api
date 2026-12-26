from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, exists, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.infra.db.study_models import (
    CardRow,
    NoteRow,
    NoteTypeFieldRow,
    NoteTypeRow,
    NoteTypeTemplateRow,
)
from app.infra.repositories.locks import lock_owner


class NoteTypes:
    def __init__(self, session: AsyncSession, user_id: UUID) -> None:
        self._session = session
        self._user_id = user_id

    async def get(self, note_type_id: UUID, *, lock: bool = False) -> NoteTypeRow | None:
        query = select(NoteTypeRow).where(
            NoteTypeRow.id == note_type_id, NoteTypeRow.user_id == self._user_id
        )
        if lock:
            query = query.with_for_update()
        return await self._session.scalar(query)

    async def lock_names(self) -> set[str]:
        await lock_owner(self._session, self._user_id)
        return await self.names()

    async def names(self) -> set[str]:
        query = select(NoteTypeRow.name).where(NoteTypeRow.user_id == self._user_id)
        return {name.lower() for name in await self._session.scalars(query)}

    async def page(self, after: UUID | None, size: int) -> Sequence[NoteTypeRow]:
        query = (
            select(NoteTypeRow)
            .where(NoteTypeRow.user_id == self._user_id)
            .options(defer(NoteTypeRow.css, raiseload=True))
        )
        if after is not None:
            query = query.where(NoteTypeRow.id > after)
        return (await self._session.scalars(query.order_by(NoteTypeRow.id).limit(size))).all()

    async def fields_of(self, note_type_ids: Sequence[UUID]) -> Sequence[NoteTypeFieldRow]:
        query = (
            select(NoteTypeFieldRow)
            .where(NoteTypeFieldRow.note_type_id.in_(note_type_ids))
            .order_by(NoteTypeFieldRow.ord)
        )
        return (await self._session.scalars(query)).all()

    async def templates_of(self, note_type_ids: Sequence[UUID]) -> Sequence[NoteTypeTemplateRow]:
        query = (
            select(NoteTypeTemplateRow)
            .where(NoteTypeTemplateRow.note_type_id.in_(note_type_ids))
            .order_by(NoteTypeTemplateRow.ord)
        )
        return (await self._session.scalars(query)).all()

    async def new_ids(self, count: int) -> Sequence[UUID]:
        query = select(func.uuidv7()).select_from(func.generate_series(1, count).alias())
        return (await self._session.scalars(query)).all()

    async def add(self, values: dict[str, object]) -> NoteTypeRow:
        query = insert(NoteTypeRow).values(user_id=self._user_id, **values).returning(NoteTypeRow)
        return (await self._session.scalars(query)).one()

    async def add_parts(
        self, fields: list[dict[str, object]], templates: list[dict[str, object]]
    ) -> None:
        await self._session.execute(insert(NoteTypeFieldRow), fields)
        await self._session.execute(insert(NoteTypeTemplateRow), templates)

    async def remove_parts(self, note_type_id: UUID) -> None:
        for model in (NoteTypeFieldRow, NoteTypeTemplateRow):
            await self._session.execute(delete(model).where(model.note_type_id == note_type_id))

    async def rename_fields(self, names: dict[UUID, str]) -> None:
        for field_id in names:
            await self._rename_field(field_id, field_id.hex)
        for field_id, name in names.items():
            await self._rename_field(field_id, name)

    async def _rename_field(self, field_id: UUID, name: str) -> None:
        await self._session.execute(
            update(NoteTypeFieldRow).where(NoteTypeFieldRow.id == field_id).values(name=name)
        )

    async def change_template(self, template_id: UUID, values: dict[str, str]) -> None:
        await self._session.execute(
            update(NoteTypeTemplateRow)
            .where(NoteTypeTemplateRow.id == template_id)
            .values(**values)
        )

    async def has_notes(self, note_type_id: UUID) -> bool:
        query = select(
            exists().where(NoteRow.note_type_id == note_type_id, NoteRow.user_id == self._user_id)
        )
        return bool(await self._session.scalar(query))

    async def notes_after(
        self, note_type_id: UUID, after: UUID | None, size: int
    ) -> Sequence[tuple[UUID, dict[str, str]]]:
        query = select(NoteRow.id, NoteRow.fields).where(
            NoteRow.note_type_id == note_type_id, NoteRow.user_id == self._user_id
        )
        if after is not None:
            query = query.where(NoteRow.id > after)
        rows = await self._session.execute(query.order_by(NoteRow.id).limit(size))
        return [(note_id, fields) for note_id, fields in rows]

    async def cards_of(self, note_ids: Sequence[UUID]) -> dict[UUID, dict[UUID, list[int]]]:
        query = select(CardRow.note_id, CardRow.template_id, func.array_agg(CardRow.ord)).where(
            CardRow.note_id.in_(note_ids)
        )
        rows = await self._session.execute(query.group_by(CardRow.note_id, CardRow.template_id))
        cards: dict[UUID, dict[UUID, list[int]]] = {}
        for note_id, template_id, numbers in rows:
            cards.setdefault(note_id, {})[template_id] = list(numbers)
        return cards
