from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.queue import logical_day
from app.domain.refusals import Precondition, Refusal, not_found
from app.domain.scheduling import CardState
from app.infra.db.study_models import CardRow
from app.infra.repositories.decks import Decks
from app.infra.repositories.notes import Cards
from app.services.clock import Clock
from app.services.decks import StudyClock, deck_not_found
from app.services.notes import Card, described_card
from app.services.refusing import refusing

logger = structlog.get_logger()


def card_not_found() -> Refusal:
    return not_found("card_not_found", "There is no card with this id.")


@dataclass(frozen=True, slots=True, kw_only=True)
class CardChanges:
    suspended: bool | None
    buried: bool | None
    deck_id: UUID | None
    reset: bool


def _forget_study(row: CardRow) -> None:
    row.state = CardState.NEW.value
    row.due = None
    row.stability = None
    row.difficulty = None
    row.ease_factor = None
    row.interval_days = 0
    row.step = None
    row.reps = 0
    row.lapses = 0
    row.last_review = None
    row.buried_until = None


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
        with refusing({}):
            async with self.sessions.begin() as session:
                row = await Cards(session, user_id).get(card_id, lock=True)
                if row is None:
                    raise card_not_found()
                expected.check(row.version)
                await self._place(session, user_id, row, changes)
                if changes.suspended is not None:
                    row.suspended = changes.suspended
                if changes.buried is not None:
                    today = logical_day(
                        self.clock(), ZoneInfo(study.timezone), study.day_start_hour
                    ).date
                    row.buried_until = today + timedelta(days=1) if changes.buried else None
                row.version += 1
        logger.info("card.changed")
        return described_card(row)

    async def _place(
        self, session: AsyncSession, user_id: UUID, row: CardRow, changes: CardChanges
    ) -> None:
        deck_id = changes.deck_id or row.deck_id
        moves = deck_id != row.deck_id
        if not moves and not changes.reset:
            return
        if await Decks(session, user_id).get(deck_id, lock=True) is None:
            raise deck_not_found()
        if changes.reset:
            _forget_study(row)
        if row.state == CardState.NEW.value:
            row.new_position = await Cards(session, user_id).next_position(deck_id)
        row.deck_id = deck_id
