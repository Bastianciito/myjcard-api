from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.refusals import Precondition
from app.services.clock import Clock
from app.services.decks import StudyClock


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
class NoteService:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock

    async def create(self, user_id: UUID, deck_id: UUID, new: NewNote) -> Note:
        raise NotImplementedError

    async def page(
        self, user_id: UUID, query: str, after: UUID | None, size: int, study: StudyClock
    ) -> list[NoteSummary]:
        raise NotImplementedError

    async def get(self, user_id: UUID, note_id: UUID) -> Note:
        raise NotImplementedError

    async def change(
        self, user_id: UUID, note_id: UUID, expected: Precondition, changes: NoteChanges
    ) -> Note:
        raise NotImplementedError

    async def delete(self, user_id: UUID, note_id: UUID) -> None:
        raise NotImplementedError
