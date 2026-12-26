import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import monotonic
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.refusals import Refusal, conflict, invalid
from app.infra.db.limits import limit_next_statements
from app.services.refusing import DatabaseFailure, query_was_canceled

SEARCH_SECONDS = 3.0
TURN_WAIT_SECONDS = 3.0
SEARCHES_AT_ONCE = 2


def search_too_slow() -> Refusal:
    return invalid("search_too_slow", "The search takes too long: ask for less.")


@dataclass(slots=True)
class Deadline:
    at: float

    async def bound(self, session: AsyncSession) -> None:
        milliseconds = int((self.at - monotonic()) * 1000)
        if milliseconds <= 0:
            raise search_too_slow()
        await limit_next_statements(session, milliseconds)


@dataclass(slots=True)
class _User:
    free: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(SEARCHES_AT_ONCE))
    searches: int = 0


@dataclass(slots=True)
class SearchTurns:
    users: dict[UUID, _User] = field(default_factory=dict)

    @asynccontextmanager
    async def turn(self, user_id: UUID) -> AsyncIterator[Deadline]:
        user = self.users.setdefault(user_id, _User())
        user.searches += 1
        try:
            await _take(user.free)
            try:
                yield Deadline(monotonic() + SEARCH_SECONDS)
            except DatabaseFailure as error:
                if query_was_canceled(error):
                    raise search_too_slow() from None
                raise
            finally:
                user.free.release()
        finally:
            user.searches -= 1
            if not user.searches:
                del self.users[user_id]


async def _take(free: asyncio.Semaphore) -> None:
    try:
        async with asyncio.timeout(TURN_WAIT_SECONDS):
            await free.acquire()
    except TimeoutError:
        raise conflict("conflict", "Other searches are still running: try again.") from None
