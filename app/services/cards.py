from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.refusals import Precondition
from app.services.clock import Clock
from app.services.decks import StudyClock
from app.services.notes import Card


@dataclass(frozen=True, slots=True, kw_only=True)
class CardChanges:
    suspended: bool | None
    buried: bool | None
    deck_id: UUID | None
    reset: bool


@dataclass(frozen=True, slots=True)
class CardService:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock

    async def change(
        self,
        user_id: UUID,
        card_id: UUID,
        expected: Precondition,
        changes: CardChanges,
        study: StudyClock,
    ) -> Card:
        raise NotImplementedError
