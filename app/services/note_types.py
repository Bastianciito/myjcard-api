import asyncio
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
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
from app.infra.repositories.note_types import NoteTypes, StoredNote
from app.services.refusing import refusing

NOTES_PER_BATCH = 50
CHECK_SECONDS = 60.0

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


async def _expected(
    repository: NoteTypes, note_type_id: UUID, expected: Precondition, *, lock: bool = False
) -> tuple[NoteTypeRow, NoteType]:
    row = await repository.get(note_type_id, lock=lock)
    if row is None:
        raise note_type_not_found()
    expected.check(row.version)
    [before] = await _complete(repository, [row])
    return row, before


async def _parts_after(
    repository: NoteTypes, before: NoteType, changes: NoteTypeChanges
) -> tuple[list[Field], list[Template]]:
    new_ids = await _ids_for_new(repository, changes.fields, changes.templates)
    fields = _fields_after(before.fields, changes.fields, new_ids)
    templates = _templates_after(before.templates, changes.templates, new_ids)
    return fields, templates


def _check_shape(before: NoteType, fields: Sequence[Field], templates: Sequence[Template]) -> None:
    if _shape(fields, templates) != _shape(before.fields, before.templates):
        raise _in_use()


def _changed_templates(
    before: NoteType, fields: Sequence[Field], templates: Sequence[Template]
) -> dict[UUID, TemplateSource]:
    old = {item.id: (item.front, item.back) for item in before.templates}
    renamed = [field.name for field in fields] != [field.name for field in before.fields]
    return {
        item.id: TemplateSource(item.front, item.back)
        for item in templates
        if renamed or (item.front, item.back) != old[item.id]
    }


type Reading = Callable[[], AbstractAsyncContextManager[NoteTypes]]


class _TemplateCheck:
    def __init__(
        self, before: NoteType, fields: Sequence[Field], templates: Sequence[Template]
    ) -> None:
        self.parts = (before.fields, before.templates)
        self._kind = NoteKind(before.kind)
        self._fields = fields
        self._changed = _changed_templates(before, fields, templates)
        self._deadline = monotonic() + CHECK_SECONDS
        self._checked: dict[UUID, int] = {}

    @property
    def is_needed(self) -> bool:
        return bool(self._changed)

    def within_time(self) -> None:
        if monotonic() > self._deadline:
            raise invalid(
                "note_type_too_large",
                f"Checking the notes of this type takes over {CHECK_SECONDS:.0f} s.",
            )

    async def run(self, note_type_id: UUID, reading: "Reading") -> None:
        async with reading() as repository:
            versions = await repository.note_versions(note_type_id)
        pending = [
            note_id
            for note_id, version in versions.items()
            if self._checked.get(note_id) != version
        ]
        for start in range(0, len(pending), NOTES_PER_BATCH):
            self.within_time()
            async with reading() as repository:
                notes = await repository.notes_with_cards(pending[start : start + NOTES_PER_BATCH])
            await asyncio.to_thread(self._try, notes)

    def _try(self, notes: Sequence[StoredNote]) -> None:
        samples = (
            NoteSample(
                {field.name: note.fields.get(str(field.id), "") for field in self._fields},
                note.cards,
            )
            for note in notes
        )
        check_existing_cards(self._kind, self._changed, samples, self.within_time)
        self._checked.update({note.id: note.version for note in notes})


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
    checking: set[UUID]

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
        check = await self._check_needed(user_id, note_type_id, expected, changes)
        async with self._one_check_of(user_id, check):
            if check is not None:
                await check.run(note_type_id, lambda: self._reading(user_id))
            with refusing(REFUSALS):
                async with self.sessions.begin() as session:
                    repository = NoteTypes(session, user_id)
                    row, before = await _expected(repository, note_type_id, expected, lock=True)
                    fields, templates = await _parts_after(repository, before, changes)
                    if changes.fields is not None or changes.templates is not None:
                        await self._replace_parts(repository, before, fields, templates, check)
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

    async def _check_needed(
        self, user_id: UUID, note_type_id: UUID, expected: Precondition, changes: NoteTypeChanges
    ) -> _TemplateCheck | None:
        if changes.fields is None and changes.templates is None:
            return None
        async with self.sessions() as session:
            repository = NoteTypes(session, user_id)
            _, before = await _expected(repository, note_type_id, expected)
            fields, templates = await _parts_after(repository, before, changes)
            await _check(before.kind, fields, templates)
            if not await repository.has_notes(before.id):
                return None
        _check_shape(before, fields, templates)
        check = _TemplateCheck(before, fields, templates)
        return check if check.is_needed else None

    @asynccontextmanager
    async def _one_check_of(
        self, user_id: UUID, check: _TemplateCheck | None
    ) -> AsyncIterator[None]:
        if check is None:
            yield
            return
        if user_id in self.checking:
            raise conflict("conflict", "Another check of a template change is still running.")
        self.checking.add(user_id)
        try:
            yield
        finally:
            self.checking.discard(user_id)

    @asynccontextmanager
    async def _reading(self, user_id: UUID) -> AsyncIterator[NoteTypes]:
        async with self.sessions() as session:
            yield NoteTypes(session, user_id)

    async def _replace_parts(
        self,
        repository: NoteTypes,
        before: NoteType,
        fields: Sequence[Field],
        templates: Sequence[Template],
        check: _TemplateCheck | None,
    ) -> None:
        await _check(before.kind, fields, templates)
        if await repository.has_notes(before.id):
            _check_shape(before, fields, templates)
            check = check or _TemplateCheck(before, fields, templates)
            if check.parts != (before.fields, before.templates):
                raise conflict("conflict", "The note type changed: try again.")
            if check.is_needed:
                await check.run(before.id, lambda: nullcontext(repository))
        await _rewrite(repository, before, fields, templates)
