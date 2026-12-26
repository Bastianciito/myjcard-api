import asyncio
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.note_type_rules import (
    MAX_NOTE_TYPES,
    NoteSample,
    TemplateSource,
    check_definition,
    check_existing_cards,
)
from app.domain.refusals import Precondition, Refusal, conflict, invalid, not_found
from app.domain.starting_content import NoteKind
from app.infra.db.study_models import NoteTypeFieldRow, NoteTypeRow, NoteTypeTemplateRow
from app.infra.repositories.note_types import NoteTypes
from app.services.refusing import refusing

NOTES_PER_BATCH = 50

logger = structlog.get_logger()


def _in_use() -> Refusal:
    return conflict(
        "note_type_in_use",
        "Notes use this type: it cannot be deleted, nor its fields or templates "
        "added, removed or reordered.",
    )


REFUSALS = {
    "uq_note_types_user_id_name": lambda: conflict(
        "note_type_name_taken", "Another note type has this name."
    ),
    "notes_dupe_idx": lambda: conflict(
        "duplicates_exist", "There are duplicated notes: duplicates cannot be turned off."
    ),
    "fk_notes_note_type_id_note_types": _in_use,
    "fk_cards_template_id_note_type_templates": _in_use,
}


def note_type_not_found() -> Refusal:
    return not_found("note_type_not_found", "There is no note type with this id.")


@dataclass(frozen=True, slots=True)
class Field:
    id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class Template:
    id: UUID
    name: str
    front: str
    back: str


@dataclass(frozen=True, slots=True)
class NoteType:
    id: UUID
    name: str
    kind: str
    css: str
    allow_duplicates: bool
    fields: Sequence[Field]
    templates: Sequence[Template]
    version: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class NoteTypeSummary:
    id: UUID
    name: str
    kind: str
    allow_duplicates: bool
    fields: Sequence[Field]
    version: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class FieldDraft:
    id: UUID | None
    name: str


@dataclass(frozen=True, slots=True)
class TemplateDraft:
    id: UUID | None
    name: str
    front: str
    back: str


@dataclass(frozen=True, slots=True, kw_only=True)
class NewNoteType:
    name: str
    kind: NoteKind
    css: str
    allow_duplicates: bool
    fields: Sequence[FieldDraft]
    templates: Sequence[TemplateDraft]


@dataclass(frozen=True, slots=True, kw_only=True)
class NoteTypeChanges:
    name: str | None
    css: str | None
    allow_duplicates: bool | None
    fields: Sequence[FieldDraft] | None
    templates: Sequence[TemplateDraft] | None


def _field(row: NoteTypeFieldRow) -> Field:
    return Field(row.id, row.name)


def _template(row: NoteTypeTemplateRow) -> Template:
    return Template(row.id, row.name, row.front, row.back)


def _described(
    row: NoteTypeRow, fields: Sequence[Field], templates: Sequence[Template]
) -> NoteType:
    return NoteType(
        row.id,
        row.name,
        row.kind,
        row.css,
        row.allow_duplicates,
        fields,
        templates,
        row.version,
        row.created_at,
    )


async def _complete(repository: NoteTypes, rows: Sequence[NoteTypeRow]) -> list[NoteType]:
    ids = [row.id for row in rows]
    fields = await repository.fields_of(ids)
    templates = await repository.templates_of(ids)
    return [
        _described(
            row,
            [_field(item) for item in fields if item.note_type_id == row.id],
            [_template(item) for item in templates if item.note_type_id == row.id],
        )
        for row in rows
    ]


def _summarised(row: NoteTypeRow, fields: Sequence[NoteTypeFieldRow]) -> NoteTypeSummary:
    return NoteTypeSummary(
        row.id,
        row.name,
        row.kind,
        row.allow_duplicates,
        [_field(item) for item in fields if item.note_type_id == row.id],
        row.version,
        row.created_at,
    )


async def _check(
    kind: str,
    fields: Sequence[Field] | Sequence[FieldDraft],
    templates: Sequence[Template] | Sequence[TemplateDraft],
) -> None:
    await asyncio.to_thread(
        check_definition,
        NoteKind(kind),
        [field.name for field in fields],
        [TemplateSource(template.front, template.back) for template in templates],
    )


def _new_rows(
    note_type_id: UUID, fields: Sequence[Field], templates: Sequence[Template]
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    return (
        [
            {"id": field.id, "note_type_id": note_type_id, "ord": ord_, "name": field.name}
            for ord_, field in enumerate(fields)
        ],
        [
            {
                "id": template.id,
                "note_type_id": note_type_id,
                "ord": ord_,
                "name": template.name,
                "front": template.front,
                "back": template.back,
            }
            for ord_, template in enumerate(templates)
        ],
    )


def _check_ids(drafts: Sequence[UUID | None], known: set[UUID], part: str) -> None:
    given = [draft for draft in drafts if draft is not None]
    if not known.issuperset(given):
        raise not_found(f"{part}_not_found", f"This note type has no {part} with this id.")
    if len(set(given)) != len(given):
        raise invalid(f"duplicate_{part}_id", f"A {part} id is repeated.")


async def _ids_for_new(
    repository: NoteTypes, *drafts: Sequence[FieldDraft] | Sequence[TemplateDraft] | None
) -> Iterator[UUID]:
    new = sum(draft.id is None for group in drafts if group is not None for draft in group)
    return iter(await repository.new_ids(new))


def _fields_after(
    current: Sequence[Field], drafts: Sequence[FieldDraft] | None, new_ids: Iterator[UUID]
) -> list[Field]:
    if drafts is None:
        return list(current)
    _check_ids([draft.id for draft in drafts], {field.id for field in current}, "field")
    return [Field(draft.id or next(new_ids), draft.name) for draft in drafts]


def _templates_after(
    current: Sequence[Template],
    drafts: Sequence[TemplateDraft] | None,
    new_ids: Iterator[UUID],
) -> list[Template]:
    if drafts is None:
        return list(current)
    _check_ids([draft.id for draft in drafts], {item.id for item in current}, "template")
    return [
        Template(draft.id or next(new_ids), draft.name, draft.front, draft.back) for draft in drafts
    ]


async def _check_notes(
    repository: NoteTypes,
    before: NoteType,
    fields: Sequence[Field],
    templates: Sequence[Template],
) -> None:
    old = {item.id: (item.front, item.back) for item in before.templates}
    renamed = [field.name for field in fields] != [field.name for field in before.fields]
    changed = {
        item.id: TemplateSource(item.front, item.back)
        for item in templates
        if renamed or (item.front, item.back) != old[item.id]
    }
    if not changed:
        return
    after: UUID | None = None
    while batch := await repository.notes_after(before.id, after, NOTES_PER_BATCH):
        cards = await repository.cards_of([note_id for note_id, _ in batch])
        samples = [
            NoteSample(
                {field.name: values.get(str(field.id), "") for field in fields},
                cards.get(note_id, {}),
            )
            for note_id, values in batch
        ]
        await asyncio.to_thread(check_existing_cards, NoteKind(before.kind), changed, samples)
        after = batch[-1][0]


async def _rewrite(
    repository: NoteTypes,
    before: NoteType,
    fields: Sequence[Field],
    templates: Sequence[Template],
) -> None:
    if _shape(fields, templates) != _shape(before.fields, before.templates):
        await repository.remove_parts(before.id)
        await repository.add_parts(*_new_rows(before.id, fields, templates))
        return
    old_names = {field.id: field.name for field in before.fields}
    await repository.rename_fields(
        {field.id: field.name for field in fields if field.name != old_names[field.id]}
    )
    for template, old in zip(templates, before.templates, strict=True):
        if template != old:
            await repository.change_template(
                template.id,
                {"name": template.name, "front": template.front, "back": template.back},
            )


def _shape(fields: Sequence[Field], templates: Sequence[Template]) -> tuple[list[UUID], list[UUID]]:
    return [field.id for field in fields], [template.id for template in templates]


@dataclass(frozen=True, slots=True)
class NoteTypeService:
    sessions: async_sessionmaker[AsyncSession]

    async def page(self, user_id: UUID, after: UUID | None, size: int) -> list[NoteTypeSummary]:
        async with self.sessions() as session:
            repository = NoteTypes(session, user_id)
            rows = await repository.page(after, size)
            fields = await repository.fields_of([row.id for row in rows])
        return [_summarised(row, fields) for row in rows]

    async def get(self, user_id: UUID, note_type_id: UUID) -> NoteType:
        async with self.sessions() as session:
            repository = NoteTypes(session, user_id)
            row = await repository.get(note_type_id)
            if row is None:
                raise note_type_not_found()
            [found] = await _complete(repository, [row])
        return found

    async def create(self, user_id: UUID, new: NewNoteType) -> NoteType:
        await _check(new.kind.value, new.fields, new.templates)
        with refusing(REFUSALS):
            async with self.sessions.begin() as session:
                repository = NoteTypes(session, user_id)
                if len(await repository.lock_names()) >= MAX_NOTE_TYPES:
                    raise invalid(
                        "note_type_limit_reached",
                        f"A user has at most {MAX_NOTE_TYPES} note types.",
                    )
                new_ids = await _ids_for_new(repository, new.fields, new.templates)
                fields = _fields_after((), new.fields, new_ids)
                templates = _templates_after((), new.templates, new_ids)
                row = await repository.add(
                    {
                        "name": new.name,
                        "kind": new.kind.value,
                        "css": new.css,
                        "allow_duplicates": new.allow_duplicates,
                    }
                )
                await repository.add_parts(*_new_rows(row.id, fields, templates))
        logger.info("note_type.created")
        return _described(row, fields, templates)

    async def change(
        self, user_id: UUID, note_type_id: UUID, expected: Precondition, changes: NoteTypeChanges
    ) -> NoteType:
        with refusing(REFUSALS):
            async with self.sessions.begin() as session:
                repository = NoteTypes(session, user_id)
                row = await repository.get(note_type_id, lock=True)
                if row is None:
                    raise note_type_not_found()
                expected.check(row.version)
                [before] = await _complete(repository, [row])
                new_ids = await _ids_for_new(repository, changes.fields, changes.templates)
                fields = _fields_after(before.fields, changes.fields, new_ids)
                templates = _templates_after(before.templates, changes.templates, new_ids)
                if changes.fields is not None or changes.templates is not None:
                    await self._replace_parts(repository, before, fields, templates)
                if changes.name is not None:
                    row.name = changes.name
                if changes.css is not None:
                    row.css = changes.css
                if changes.allow_duplicates is not None:
                    row.allow_duplicates = changes.allow_duplicates
                row.version += 1
        logger.info("note_type.changed")
        return _described(row, fields, templates)

    async def delete(self, user_id: UUID, note_type_id: UUID) -> None:
        with refusing(REFUSALS):
            async with self.sessions.begin() as session:
                repository = NoteTypes(session, user_id)
                row = await repository.get(note_type_id, lock=True)
                if row is None:
                    raise note_type_not_found()
                await session.delete(row)
        logger.info("note_type.deleted")

    async def _replace_parts(
        self,
        repository: NoteTypes,
        before: NoteType,
        fields: Sequence[Field],
        templates: Sequence[Template],
    ) -> None:
        await _check(before.kind, fields, templates)
        if await repository.has_notes(before.id):
            if _shape(fields, templates) != _shape(before.fields, before.templates):
                raise _in_use()
            await _check_notes(repository, before, fields, templates)
        await _rewrite(repository, before, fields, templates)
