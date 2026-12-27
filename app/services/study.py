from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.card_html import CardAudio
from app.domain.scheduling import Rating
from app.services.clock import Clock
from app.services.decks import DeckCounts, StudyClock


@dataclass(frozen=True, slots=True)
class Intervals:
    again: int
    hard: int
    good: int
    easy: int


@dataclass(frozen=True, slots=True, kw_only=True)
class StudyCard:
    card_id: UUID
    note_id: UUID
    deck_id: UUID
    version: int
    state: str
    due: datetime | None
    front: str
    back: str
    css: str
    audio_front: Sequence[CardAudio]
    audio_back: Sequence[CardAudio]
    autoplay_audio: bool
    intervals: Intervals


@dataclass(frozen=True, slots=True)
class StudyBatch:
    cards: Sequence[StudyCard]
    counts: DeckCounts


@dataclass(frozen=True, slots=True, kw_only=True)
class ScheduledCard:
    card_id: UUID
    note_id: UUID
    deck_id: UUID
    version: int
    state: str
    due: datetime | None
    interval_days: int
    reps: int
    lapses: int
    suspended: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Answer:
    card_id: UUID
    card_version: int
    rating: Rating
    client_review_id: UUID
    duration_ms: int
    deck_id: UUID | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewResult:
    client_review_id: UUID
    card: ScheduledCard
    leech: bool
    buried_card_ids: Sequence[UUID]
    counts: DeckCounts


@dataclass(frozen=True, slots=True, kw_only=True)
class UndoResult:
    client_review_id: UUID
    rating: Rating
    card: ScheduledCard
    counts: DeckCounts


@dataclass(frozen=True, slots=True)
class StudyService:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock

    async def next_cards(
        self, user_id: UUID, deck_id: UUID, limit: int, study: StudyClock
    ) -> StudyBatch:
        raise NotImplementedError

    async def review(self, user_id: UUID, answer: Answer, study: StudyClock) -> ReviewResult:
        raise NotImplementedError

    async def undo(self, user_id: UUID, deck_id: UUID | None, study: StudyClock) -> UndoResult:
        raise NotImplementedError
