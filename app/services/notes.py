import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

import structlog
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.note_rules import CardPlan, checksum, clean_tags, plan_cards, read_fields, sort_text
from app.domain.note_type_rules import TemplateSource
from app.domain.queue import LEARN_AHEAD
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
from app.services.search_turns import Deadline, SearchTurns

logger = structlog.get_logger()

ATTEMPTS = 3

REFUSALS = {
    "notes_dupe_idx": lambda: conflict(
        "duplicate_note", "A note of this type has the same first field."
    ),
}


def note_not_found() -> Refusal:
    return not_found("note_not_found", "There is no note with this id.")


def _edit_empties_card(cards: Sequence[CardRow]) -> Refusal:
    issues = [
        FieldIssue(
            ("cards", str(card.id)), "the card would be left without front", "edit_empties_card"
        )
        for card in cards
    ]
    return invalid("edit_empties_card", "The change would leave cards without front.", issues)


def _kept_changing() -> Refusal:
    return conflict("conflict", "The note or its type kept changing: try again.")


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
    buried: bool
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
    delete_cards: frozenset[UUID] = frozenset()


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
        row = await repository.get(note_type_id)
    row = row or await repository.named(reference)
    if row is None:
        raise note_type_not_found()
    return row


@dataclass(frozen=True, slots=True)
class _Type:
    id: UUID
    version: int
    allow_duplicates: bool
    schema: _Schema


async def _read_type(repository: NoteTypes, row: NoteTypeRow) -> _Type:
    note_type_id, version, allow_duplicates = row.id, row.version, row.allow_duplicates
    return _Type(note_type_id, version, allow_duplicates, await _schema(repository, row))


@dataclass(frozen=True, slots=True)
class _Content:
    values: Mapping[str, str]
    plan: Sequence[CardPlan]
    columns: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class PreparedNote:
    note_type: _Type
    content: _Content
    tags: Sequence[str]


@dataclass(frozen=True, slots=True)
class _PreparedChange:
    note_type: _Type
    note_version: int
    content: _Content | None
    tags: Sequence[str] | None


def described_card(row: CardRow, today: date | None) -> Card:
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
        today is not None and row.buried_until is not None and row.buried_until > today,
        row.buried_until,
        row.version,
    )


def _described(
    row: NoteRow, fields: Mapping[str, str], cards: Sequence[CardRow], today: date | None
) -> Note:
    return Note(
        row.id,
        row.note_type_id,
        fields,
        row.tags,
        [described_card(card, today) for card in cards],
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


def _columns(schema: _Schema, values: Mapping[str, str]) -> dict[str, object]:
    first = next(iter(values.values()))
    return {
        "fields": schema.by_id(values),
        "sort_field": sort_text(first),
        "checksum": checksum(first),
    }


async def _rendered(schema: _Schema, values: Mapping[str, str]) -> _Content:
    plan = await asyncio.to_thread(plan_cards, schema.kind, schema.templates, values)
    return _Content(values, plan, await asyncio.to_thread(_columns, schema, values))


async def prepare_note(
    sessions: async_sessionmaker[AsyncSession], user_id: UUID, deck_id: UUID, new: NewNote
) -> PreparedNote:
    async with sessions() as session:
        if await Decks(session, user_id).get(deck_id) is None:
            raise deck_not_found()
        note_types = NoteTypes(session, user_id)
        note_type = await _read_type(note_types, await _type_of_new(note_types, new.note_type))
    schema = note_type.schema
    values = read_fields(list(schema.names.values()), new.fields, complete=True)
    tags = await asyncio.to_thread(clean_tags, new.tags)
    return PreparedNote(note_type, await _rendered(schema, values), tags)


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


async def store_note(
    session: AsyncSession, user_id: UUID, deck_id: UUID, note: PreparedNote
) -> Note | None:
    note_type = await NoteTypes(session, user_id).get(note.note_type.id, share=True)
    if note_type is None or note_type.version != note.note_type.version:
        return None
    row = await Notes(session, user_id).add(
        {
            "note_type_id": note.note_type.id,
            "allow_duplicates": note.note_type.allow_duplicates,
            "tags": list(note.tags),
            **note.content.columns,
        }
    )
    await _add_cards(session, user_id, row.id, deck_id, note.content.plan)
    return _described(row, note.content.values, await Cards(session, user_id).of_note(row.id), None)


async def _prepare_change(
    sessions: async_sessionmaker[AsyncSession],
    user_id: UUID,
    note_id: UUID,
    expected: Precondition,
    changes: NoteChanges,
) -> _PreparedChange:
    async with sessions() as session:
        row = await Notes(session, user_id).get(note_id)
        if row is None:
            raise note_not_found()
        expected.check(row.version)
        note_types = NoteTypes(session, user_id)
        type_row = await note_types.get(row.note_type_id)
        if type_row is None:
            raise note_not_found()
        note_type = await _read_type(note_types, type_row)
        note_version, stored = row.version, dict(row.fields)
    content = None
    if changes.fields is not None:
        schema = note_type.schema
        changed = read_fields(list(schema.names.values()), changes.fields, complete=False)
        content = await _rendered(schema, schema.by_name(stored) | changed)
    tags = None if changes.tags is None else await asyncio.to_thread(clean_tags, changes.tags)
    return _PreparedChange(note_type, note_version, content, tags)


async def _store_change(  # noqa: PLR0913
    session: AsyncSession,
    user_id: UUID,
    note_id: UUID,
    expected: Precondition,
    change: _PreparedChange,
    *,
    delete_cards: frozenset[UUID],
    today: date,
) -> Note | None:
    notes = Notes(session, user_id)
    note_type = await NoteTypes(session, user_id).get(change.note_type.id, share=True)
    row = await notes.get(note_id, lock=True)
    if row is None or note_type is None:
        raise note_not_found()
    expected.check(row.version)
    if (note_type.version, row.version) != (change.note_type.version, change.note_version):
        return None
    cards = Cards(session, user_id)
    existing = await cards.of_note(row.id)
    emptied: list[CardRow] = []
    added: list[CardPlan] = []
    if change.content is not None:
        planned = set(change.content.plan)
        kept = {CardPlan(card.template_id, card.ord) for card in existing}
        emptied = [card for card in existing if CardPlan(card.template_id, card.ord) not in planned]
        added = [card for card in change.content.plan if card not in kept]
        if any(card.id not in delete_cards for card in emptied):
            raise _edit_empties_card(emptied)
        for column, value in change.content.columns.items():
            setattr(row, column, value)
    if change.tags is not None:
        row.tags = list(change.tags)
    row.version += 1
    row.updated_at = func.clock_timestamp()
    await session.flush()
    if emptied:
        await cards.delete(row.id, [card.id for card in emptied])
    if added:
        await _add_cards(session, user_id, row.id, existing[0].deck_id, added)
    await session.refresh(row)
    values = change.note_type.schema.by_name(row.fields)
    return _described(row, values, await cards.of_note(row.id), today)


def _search(query: str) -> tuple[Condition, ...]:
    try:
        return parse_query(query)
    except SearchError as error:
        issue = FieldIssue(("query", "q"), str(error), "invalid_search")
        raise invalid("invalid_search", "The search is badly written.", [issue]) from None


async def _deck_path(
    session: AsyncSession, decks: Decks, names: Sequence[str], deadline: Deadline
) -> str | None:
    found = None
    for name in names:
        await deadline.bound(session)
        found = await decks.child(None if found is None else found.id, name)
        if found is None:
            return None
    return None if found is None else found.path


@dataclass(frozen=True, slots=True)
class NoteService:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock
    study: StudyClock

    async def create(self, user_id: UUID, deck_id: UUID, new: NewNote) -> Note:
        for _ in range(ATTEMPTS):
            prepared = await prepare_note(self.sessions, user_id, deck_id, new)
            with refusing(REFUSALS):
                async with self.sessions.begin() as session:
                    note = await store_note(session, user_id, deck_id, prepared)
            if note is not None:
                logger.info("note.created", cards=len(note.cards))
                return note
        raise _kept_changing()

    async def page(
        self,
        user_id: UUID,
        query: str,
        after: UUID | None,
        size: int,
        turns: SearchTurns,
    ) -> list[NoteSummary]:
        conditions = _search(query)
        now = self.clock()
        day = self.study.day(now)
        window = Window(day.date, day.start, day.end, now + LEARN_AHEAD)
        async with turns.turn(user_id) as deadline, self.sessions() as session:
            decks = Decks(session, user_id)
            paths = {
                condition.term: await _deck_path(session, decks, condition.term.path, deadline)
                for condition in conditions
                if isinstance(condition.term, InDeck)
            }
            await deadline.bound(session)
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
        return _described(row, values, cards, self.study.day(self.clock()).date)

    async def change(
        self, user_id: UUID, note_id: UUID, expected: Precondition, changes: NoteChanges
    ) -> Note:
        for _ in range(ATTEMPTS):
            prepared = await _prepare_change(self.sessions, user_id, note_id, expected, changes)
            with refusing(REFUSALS):
                async with self.sessions.begin() as session:
                    note = await _store_change(
                        session,
                        user_id,
                        note_id,
                        expected,
                        prepared,
                        delete_cards=changes.delete_cards,
                        today=self.study.day(self.clock()).date,
                    )
            if note is not None:
                logger.info("note.changed")
                return note
        raise _kept_changing()

    async def delete(self, user_id: UUID, note_id: UUID) -> None:
        with refusing(REFUSALS):
            async with self.sessions.begin() as session:
                if not await Notes(session, user_id).delete(note_id):
                    raise note_not_found()
        logger.info("note.deleted")
