from dataclasses import dataclass
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.note_type_rules import MAX_NOTE_TYPES
from app.domain.seed_content import SEED_DECK_PATH, SEED_TIMEZONE, SEED_USERNAME
from app.domain.starting_content import STARTING_NOTE_TYPES
from app.infra.repositories.accounts import Accounts
from app.infra.repositories.note_types import NoteTypes
from app.infra.repositories.starting_content import add_starting_note_type
from app.services import accounts
from app.services.clock import Clock
from app.services.decks import DeckService

logger = structlog.get_logger()


class SeedError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Seeder:
    sessions: async_sessionmaker[AsyncSession]
    clock: Clock

    async def run(self, password: str | None) -> bool:
        if not await accounts.has_user(self.sessions):
            await self._create_user(password)
        async with self.sessions() as session:
            owner = await Accounts(session).owner()
        if owner is None:
            raise SeedError("the user is gone: run seed-dev again")
        decks = DeckService(self.sessions, self.clock)
        created = await decks.named(owner.id, SEED_DECK_PATH) is None
        if created:
            await self._add_missing_note_types(owner.id)
            await self._add_example_deck(decks, owner.id)
        logger.info("seed.finished", created=created)
        return created

    async def _create_user(self, password: str | None) -> None:
        if not password:
            raise SeedError("set MYJCARD_SEED_PASSWORD to create the user")
        await accounts.create_user(
            self.sessions, self.clock, SEED_USERNAME, SEED_TIMEZONE, password
        )

    async def _add_example_deck(self, decks: DeckService, user_id: UUID) -> None:
        parent_id: UUID | None = None
        for level, name in enumerate(SEED_DECK_PATH, start=1):
            deck = await decks.named(user_id, SEED_DECK_PATH[:level])
            if deck is None:
                deck = await decks.create(user_id, name, parent_id, None)
            parent_id = deck.id

    async def _add_missing_note_types(self, user_id: UUID) -> None:
        async with self.sessions.begin() as session:
            present = await NoteTypes(session, user_id).lock_names()
            missing = [item for item in STARTING_NOTE_TYPES if item.name.lower() not in present]
            if len(present) + len(missing) > MAX_NOTE_TYPES:
                raise SeedError(
                    f"a user has at most {MAX_NOTE_TYPES} note types: delete some and run again"
                )
            for note_type in missing:
                await add_starting_note_type(session, user_id, note_type)
