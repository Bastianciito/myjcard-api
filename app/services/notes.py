import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.note_rules import CardPlan, checksum, clean_tags, plan_cards, read_fields, sort_text
from app.domain.note_type_rules import TemplateSource
from app.domain.queue import LEARN_AHEAD, logical_day
from app.domain.refusals import FieldIssue, Precondition, Refusal, conflict, invalid, not_found
from app.domain.scheduling import CardState
from app.domain.search import Condition, InDeck, SearchError, parse_query
from app.domain.starting_content import NoteKind
from app.infra.db.study_models import CardRow, NoteRow, NoteTypeRow
from app.infra.repositories.decks import Decks, Window
from app.infra.repositories.note_types import NoteTypes
from app.infra.repositories.notes import Cards, Notes
from app.infra.repositories.search import search_clause
from app.services.clock import Clock
from app.services.decks import StudyClock, deck_not_found
from app.services.note_types import note_type_not_found
from app.services.refusing import refusing

logger = structlog.get_logger()

REFUSALS = {
    "notes_dupe_idx": lambda: conflict(
        "duplicate_note", "A note of this type has the same first field."
    ),
}


def note_not_found() -> Refusal:
    return not_found("note_not_found", "There is no note with this id.")


def _edit_empties_card() -> Refusal:
    return invalid("edit_empties_card", "The change would leave an existing card without front.")


@dataclass(frozen=True, slots=True)
class Card:
    id: UUID
    note_id: UUID
    deck_id: UUID
    template_id: UUID
    ord: int
    state: str
    due: datetime | None
    interval_days: int
    reps: int
    lapses: int
    last_review: datetime | None
    suspended: bool
    buried_until: date | None
    version: int


@dataclass(frozen=True, slots=True)
class Note:
    id: UUID
    note_type_id: UUID
    fields: Mapping[str, str]
    tags: Sequence[str]
    cards: Sequence[Card]
    version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class NoteSummary:
    id: UUID
    note_type_id: UUID
    sort_field: str
    tags: Sequence[str]
    version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class NewNote:
    note_type: str
    fields: Mapping[str, str]
    tags: Sequence[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class NoteChanges:
    fields: Mapping[str, str] | None
    tags: Sequence[str] | None


@dataclass(frozen=True, slots=True)
class _Schema:
    kind: NoteKind
    names: Mapping[UUID, str]
    templates: Mapping[UUID, TemplateSource]

    def by_name(self, stored: Mapping[str, str]) -> dict[str, str]:
        return {name: stored.get(str(field_id), "") for field_id, name in self.names.items()}

    def by_id(self, values: Mapping[str, str]) -> dict[str, str]:
        return {str(field_id): values[name] for field_id, name in self.names.items()}


async def _schema(repository: NoteTypes, row: NoteTypeRow) -> _Schema:
    fields = await repository.fields_of([row.id])
    templates = await repository.templates_of([row.id])
    return _Schema(
        NoteKind(row.kind),
        {field.id: field.name for field in fields},
        {item.id: TemplateSource(item.front, item.back) for item in templates},
    )


async def _type_of_new(repository: NoteTypes, reference: str) -> NoteTypeRow:
    try:
        note_type_id = UUID(reference)
    except ValueError:
        row = None
    else:
        row = await repository.get(note_type_id, share=True)
    row = row or await repository.named(reference, share=True)
    if row is None:
        raise note_type_not_found()
    return row


def described_card(row: CardRow) -> Card:
    return Card(
        row.id,
        row.note_id,
        row.deck_id,
        row.template_id,
        row.ord,
        CardState(row.state).name.lower(),
        row.due,
        row.interval_days,
        row.reps,
        row.lapses,
        row.last_review,
        row.suspended,
        row.buried_until,
        row.version,
    )


def _described(row: NoteRow, fields: Mapping[str, str], cards: Sequence[CardRow]) -> Note:
    return Note(
        row.id,
        row.note_type_id,
        fields,
        row.tags,
        [described_card(card) for card in cards],
        row.version,
        row.created_at,
        row.updated_at,
    )


def _summarised(row: NoteRow) -> NoteSummary:
    return NoteSummary(
        row.id,
        row.note_type_id,
        row.sort_field,
        row.tags,
        row.version,
        row.created_at,
        row.updated_at,
    )


def _content(schema: _Schema, values: Mapping[str, str]) -> dict[str, object]:
    first = next(iter(values.values()))
    return {
        "fields": schema.by_id(values),
        "sort_field": sort_text(first),
        "checksum": checksum(first),
    }


async def _add_cards(
    session: AsyncSession,
    user_id: UUID,
    note_id: UUID,
    deck_id: UUID,
    plan: Sequence[CardPlan],
) -> None:
    if await Decks(session, user_id).get(deck_id, lock=True) is None:
        raise deck_not_found()
    cards = Cards(session, user_id)
    position = await cards.next_position(deck_id)
    await cards.add(
        [
            {
                "note_id": note_id,
                "deck_id": deck_id,
                "template_id": card.template_id,
                "ord": card.ord,
                "new_position": position + offset,
            }
            for offset, card in enumerate(plan)
        ]
    )


async def write_note(session: AsyncSession, user_id: UUID, deck_id: UUID, new: NewNote) -> Note:
    if await Decks(session, user_id).get(deck_id) is None:
        raise deck_not_found()
    note_types = NoteTypes(session, user_id)
    note_type = await _type_of_new(note_types, new.note_type)
    schema = await _schema(note_types, note_type)
    values = read_fields(list(schema.names.values()), new.fields, complete=True)
    tags = await asyncio.to_thread(clean_tags, new.tags)
    plan = await asyncio.to_thread(plan_cards, schema.kind, schema.templates, values)
    content = await asyncio.to_thread(_content, schema, values)
    row = await Notes(session, user_id).add(
        {
            "note_type_id": note_type.id,
            "allow_duplicates": note_type.allow_duplicates,
            "tags": tags,
            **content,
        }
    )
    await _add_cards(session, user_id, row.id, deck_id, plan)
    return _described(row, values, await Cards(session, user_id).of_note(row.id))


async def _change_fields(
    session: AsyncSession,
    user_id: UUID,
    row: NoteRow,
    schema: _Schema,
    sent: Mapping[str, str],
) -> None:
    changed = read_fields(list(schema.names.values()), sent, complete=False)
    values = schema.by_name(row.fields) | changed
    plan = await asyncio.to_thread(plan_cards, schema.kind, schema.templates, values)
    cards = await Cards(session, user_id).of_note(row.id)
    existing = {CardPlan(card.template_id, card.ord) for card in cards}
    if not existing.issubset(plan):
        raise _edit_empties_card()
    added = [card for card in plan if card not in existing]
    if added:
        await _add_cards(session, user_id, row.id, cards[0].deck_id, added)
    for column, value in (await asyncio.to_thread(_content, schema, values)).items():
        setattr(row, column, value)


def _search(query: str) -> tuple[Condition, ...]:
    try:
        return parse_query(query)
    except SearchError as error:
        issue = FieldIssue(("query", "q"), str(error), "invalid_search")
        raise invalid("invalid_search", "The search is badly written.", [issue]) from None


async def _deck_path(decks: Decks, names: Sequence[str]) -> str | None:
    found = None
    for name in names:
        found = await decks.child(None if found is None else found.id, name)
        if found is None:
            return None
    return None if found is None else found.path


@dataclass(frozen=True, slots=True)
class NoteService:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock

    async def create(self, user_id: UUID, deck_id: UUID, new: NewNote) -> Note:
        with refusing(REFUSALS):
            async with self.sessions.begin() as session:
                note = await write_note(session, user_id, deck_id, new)
        logger.info("note.created", cards=len(note.cards))
        return note

    async def page(
        self, user_id: UUID, query: str, after: UUID | None, size: int, study: StudyClock
    ) -> list[NoteSummary]:
        conditions = _search(query)
        now = self.clock()
        day = logical_day(now, ZoneInfo(study.timezone), study.day_start_hour)
        window = Window(day.date, day.start, day.end, now + LEARN_AHEAD)
        async with self.sessions() as session:
            decks = Decks(session, user_id)
            paths = {
                condition.term: await _deck_path(decks, condition.term.path)
                for condition in conditions
                if isinstance(condition.term, InDeck)
            }
            rows = await Notes(session, user_id).matching(
                [search_clause(item, user_id, window, paths) for item in conditions], after, size
            )
        return [_summarised(row) for row in rows]

    async def get(self, user_id: UUID, note_id: UUID) -> Note:
        async with self.sessions() as session:
            row = await Notes(session, user_id).get(note_id)
            if row is None:
                raise note_not_found()
            note_types = NoteTypes(session, user_id)
            fields = await note_types.fields_of([row.note_type_id])
            cards = await Cards(session, user_id).of_note(row.id)
        values = {field.name: row.fields.get(str(field.id), "") for field in fields}
        return _described(row, values, cards)

    async def change(
        self, user_id: UUID, note_id: UUID, expected: Precondition, changes: NoteChanges
    ) -> Note:
        with refusing(REFUSALS):
            async with self.sessions.begin() as session:
                note = await self._changed(session, user_id, note_id, expected, changes)
        logger.info("note.changed")
        return note

    async def _changed(
        self,
        session: AsyncSession,
        user_id: UUID,
        note_id: UUID,
        expected: Precondition,
        changes: NoteChanges,
    ) -> Note:
        notes = Notes(session, user_id)
        note_types = NoteTypes(session, user_id)
        found = await notes.get(note_id)
        if found is None:
            raise note_not_found()
        note_type = await note_types.get(found.note_type_id, share=True)
        row = await notes.get(note_id, lock=True)
        if row is None or note_type is None:
            raise note_not_found()
        expected.check(row.version)
        schema = await _schema(note_types, note_type)
        if changes.fields is not None:
            await _change_fields(session, user_id, row, schema, changes.fields)
        if changes.tags is not None:
            row.tags = await asyncio.to_thread(clean_tags, changes.tags)
        row.version += 1
        row.updated_at = func.clock_timestamp()
        await session.flush()
        await session.refresh(row)
        cards = await Cards(session, user_id).of_note(row.id)
        return _described(row, schema.by_name(row.fields), cards)

    async def delete(self, user_id: UUID, note_id: UUID) -> None:
        with refusing(REFUSALS):
            async with self.sessions.begin() as session:
                if not await Notes(session, user_id).delete(note_id):
                    raise note_not_found()
        logger.info("note.deleted")
