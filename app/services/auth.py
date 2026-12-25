from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.auth.login_guard import LoginGuard
from app.domain.auth.networks import Client, network_of
from app.domain.auth.sessions import (
    SEEN_INTERVAL,
    is_session_valid,
    new_session_id,
    session_digest,
)
from app.domain.auth.usernames import normalize_username
from app.domain.principal import Principal
from app.infra.db.models import UserRow
from app.infra.password_checker import PasswordChecker
from app.infra.repositories.accounts import Accounts, AuditEvent
from app.services.clock import Clock, steady_clock

PASSWORD_CHECKS_IF_THE_HASH_CHANGES = 2

logger = structlog.get_logger()

type Sessions = async_sessionmaker[AsyncSession]


class HashChanged(Exception):  # noqa: N818
    pass


@dataclass(frozen=True, slots=True)
class CurrentUser:
    id: UUID
    username: str
    timezone: str
    day_start_hour: int


@dataclass(frozen=True, slots=True)
class OpenedSession:
    user: CurrentUser
    session_id: str = field(repr=False)


@dataclass(slots=True)
class LoginMemory:
    guard: LoginGuard = field(default_factory=LoginGuard)
    checker: PasswordChecker = field(default_factory=PasswordChecker)
    clock: Clock = field(default_factory=steady_clock)
    knows_past_networks: bool = False


@dataclass(frozen=True, slots=True)
class AuthService:
    sessions: Sessions
    memory: LoginMemory
    clock: Clock

    async def login(
        self, username: str, password: str, client: Client, replaced: str | None
    ) -> OpenedSession | None:
        await self._remember_past_networks()
        network = network_of(client.address)
        with self.memory.guard.check(network, self.memory.clock()):
            opened = await self._checked(username, password, client, replaced)
            if opened is None:
                self.memory.guard.failed(network, self.memory.clock())
                await self._record_failure(username, client)
                logger.info("auth.login_failed")
                return None
            self.memory.guard.succeeded(network, self.memory.clock())
        logger.info("auth.login_succeeded", principal=Principal(opened.user.id))
        return opened

    async def current_user(self, session_id: str) -> CurrentUser | None:
        now = self.clock()
        digest = session_digest(session_id)
        async with self.sessions() as session:
            accounts = Accounts(session)
            found = await accounts.session_of(digest)
            if found is None:
                return None
            opened, user = found
            if not is_session_valid(opened.expires_at, opened.last_seen_at, now):
                return None
            current = _current(user)
            if now - opened.last_seen_at >= SEEN_INTERVAL:
                await accounts.touch_session(digest, now)
                await session.commit()
        return current

    async def logout(self, session_id: str) -> None:
        async with self.sessions.begin() as session:
            await Accounts(session).delete_session(session_digest(session_id))

    async def _remember_past_networks(self) -> None:
        if self.memory.knows_past_networks:
            return
        async with self.sessions() as session:
            past = await Accounts(session).successful_addresses(self.clock())
        self.memory.guard.remember((network_of(address), seen_at) for address, seen_at in past)
        self.memory.knows_past_networks = True

    async def _checked(
        self, username: str, password: str, client: Client, replaced: str | None
    ) -> OpenedSession | None:
        for _ in range(PASSWORD_CHECKS_IF_THE_HASH_CHANGES):
            try:
                return await self._checked_once(username, password, client, replaced)
            except HashChanged:
                continue
        return None

    async def _checked_once(
        self, username: str, password: str, client: Client, replaced: str | None
    ) -> OpenedSession | None:
        async with self.sessions() as session:
            user = await Accounts(session).user_named(normalize_username(username))
        encoded = None if user is None else user.password_hash
        if not await self.memory.checker.matches(password, encoded) or encoded is None:
            return None
        renewed = await self.memory.checker.renewed(password, encoded)
        return await self._open_session(encoded, renewed, client, replaced)

    async def _open_session(
        self, checked_hash: str, renewed: str | None, client: Client, replaced: str | None
    ) -> OpenedSession:
        now: datetime = self.clock()
        session_id = new_session_id()
        async with self.sessions.begin() as session:
            accounts = Accounts(session)
            user = await accounts.owner(lock=True)
            if user is None or user.password_hash != checked_hash:
                raise HashChanged
            if renewed is not None:
                user.password_hash = renewed
            if replaced is not None:
                await accounts.delete_session(session_digest(replaced))
            await accounts.purge(now)
            await accounts.add_session(user.id, session_digest(session_id), client, now)
            await accounts.record(AuditEvent.LOGIN_SUCCEEDED, user.id, client, now)
            return OpenedSession(_current(user), session_id)

    async def _record_failure(self, username: str, client: Client) -> None:
        async with self.sessions.begin() as session:
            accounts = Accounts(session)
            user = await accounts.user_named(normalize_username(username))
            await accounts.record(
                AuditEvent.LOGIN_FAILED, None if user is None else user.id, client, self.clock()
            )


def _current(user: UserRow) -> CurrentUser:
    return CurrentUser(user.id, user.username, user.timezone, user.day_start_hour)
