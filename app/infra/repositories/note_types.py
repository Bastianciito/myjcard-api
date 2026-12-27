from collections.abc import Sequence
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class StoredNote:
    id: UUID
    version: int
    fields: dict[str, str]
    cards: dict[UUID, list[int]]


class NoteTypes:
    def __init__(self, session: AsyncSession, user_id: UUID) -> None:
        self._session = session
        self._user_id = user_id

    async def get(
        self, note_type_id: UUID, *, lock: bool = False, share: bool = False
    ) -> NoteTypeRow | None:
        query = select(NoteTypeRow).where(
            NoteTypeRow.id == note_type_id, NoteTypeRow.user_id == self._user_id
        )
        if lock or share:
            query = query.with_for_update(read=share)
        return await self._session.scalar(query.execution_options(populate_existing=True))

    async def named(self, name: str, *, share: bool = False) -> NoteTypeRow | None:
        query = select(NoteTypeRow).where(
            NoteTypeRow.name == name, NoteTypeRow.user_id == self._user_id
        )
        if share:
            query = query.with_for_update(read=True)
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

    async def note_versions(self, note_type_id: UUID) -> dict[UUID, int]:
        query = select(NoteRow.id, NoteRow.version).where(
            NoteRow.note_type_id == note_type_id, NoteRow.user_id == self._user_id
        )
        rows = await self._session.execute(query)
        return {note_id: version for note_id, version in rows}  # noqa: C416

    async def notes_with_cards(self, note_ids: Sequence[UUID]) -> list[StoredNote]:
        query = (
            select(
                NoteRow.id,
                NoteRow.version,
                NoteRow.fields,
                func.array_agg(CardRow.template_id),
                func.array_agg(CardRow.ord),
            )
            .outerjoin(CardRow, CardRow.note_id == NoteRow.id)
            .where(NoteRow.id.in_(note_ids), NoteRow.user_id == self._user_id)
            .group_by(NoteRow.id)
        )
        return [
            StoredNote(note_id, version, fields, _cards_by_template(templates, numbers))
            for note_id, version, fields, templates, numbers in await self._session.execute(query)
        ]


def _cards_by_template(
    templates: Sequence[UUID | None], numbers: Sequence[int]
) -> dict[UUID, list[int]]:
    cards: dict[UUID, list[int]] = {}
    for template_id, number in zip(templates, numbers, strict=True):
        if template_id is not None:
            cards.setdefault(template_id, []).append(number)
    return cards
