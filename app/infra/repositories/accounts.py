from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CursorResult, and_, delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.dml import Delete

from app.domain.auth.networks import Address, Client
from app.domain.auth.sessions import SEEN_INTERVAL, SESSION_IDLE_LIFETIME, SESSION_LIFETIME
from app.infra.db.models import AuditRow, SessionRow, UserRow

FAILED_LOGIN_RETENTION = timedelta(days=30)
AUDIT_RETENTION = timedelta(days=180)
MAX_USER_AGENT_CHARS = 256


class AuditEvent(StrEnum):
    LOGIN_SUCCEEDED = "login.succeeded"
    LOGIN_FAILED = "login.failed"
    USER_CREATED = "user.created"
    PASSWORD_CHANGED = "password.changed"  # noqa: S105


@dataclass(frozen=True, slots=True)
class Purged:
    sessions: int
    audit_entries: int


class Accounts:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def user_named(self, username: str) -> UserRow | None:
        if "\x00" in username:
            return None
        return await self._session.scalar(select(UserRow).where(UserRow.username == username))

    async def owner(self, *, lock: bool = False) -> UserRow | None:
        query = select(UserRow).execution_options(populate_existing=True)
        return await self._session.scalar(query.with_for_update() if lock else query)

    async def add_user(self, username: str, password_hash: str, timezone: str) -> UUID:
        user = UserRow(username=username, password_hash=password_hash, timezone=timezone)
        self._session.add(user)
        await self._session.flush()
        return user.id

    async def session_of(self, digest: bytes) -> tuple[SessionRow, UserRow] | None:
        query = (
            select(SessionRow, UserRow)
            .join(UserRow, UserRow.id == SessionRow.user_id)
            .where(SessionRow.id_sha256 == digest)
        )
        row = (await self._session.execute(query)).one_or_none()
        return None if row is None else (row[0], row[1])

    async def add_session(
        self, user_id: UUID, digest: bytes, client: Client, now: datetime
    ) -> None:
        await self._session.execute(
            insert(SessionRow).values(
                user_id=user_id,
                id_sha256=digest,
                user_agent=_short(client.user_agent),
                created_at=now,
                last_seen_at=now,
                expires_at=now + SESSION_LIFETIME,
            )
        )

    async def touch_session(self, digest: bytes, now: datetime) -> None:
        await self._session.execute(
            update(SessionRow)
            .where(SessionRow.id_sha256 == digest, SessionRow.last_seen_at <= now - SEEN_INTERVAL)
            .values(last_seen_at=now)
        )

    async def delete_session(self, digest: bytes) -> None:
        await self._session.execute(delete(SessionRow).where(SessionRow.id_sha256 == digest))

    async def delete_sessions_of(self, user_id: UUID) -> int:
        return await self._deleted(delete(SessionRow).where(SessionRow.user_id == user_id))

    async def record(
        self, event: AuditEvent, user_id: UUID | None, client: Client, now: datetime
    ) -> None:
        await self._session.execute(
            insert(AuditRow).values(
                user_id=user_id,
                event=event.value,
                ip=client.address,
                user_agent=_short(client.user_agent),
                created_at=now,
            )
        )

    async def successful_addresses(self, now: datetime) -> Sequence[tuple[Address, datetime]]:
        query = (
            select(AuditRow.ip, func.max(AuditRow.created_at))
            .where(
                AuditRow.event == AuditEvent.LOGIN_SUCCEEDED.value,
                AuditRow.ip.is_not(None),
                AuditRow.created_at > now - AUDIT_RETENTION,
            )
            .group_by(AuditRow.ip)
        )
        rows = await self._session.execute(query)
        return [(address, seen_at) for address, seen_at in rows if address is not None]

    async def purge(self, now: datetime) -> Purged:
        sessions = delete(SessionRow).where(
            or_(
                SessionRow.expires_at <= now,
                SessionRow.last_seen_at <= now - SESSION_IDLE_LIFETIME,
            )
        )
        audit_entries = delete(AuditRow).where(
            or_(
                AuditRow.created_at <= now - AUDIT_RETENTION,
                and_(
                    AuditRow.event == AuditEvent.LOGIN_FAILED.value,
                    AuditRow.created_at <= now - FAILED_LOGIN_RETENTION,
                ),
            )
        )
        return Purged(await self._deleted(sessions), await self._deleted(audit_entries))

    async def _deleted(self, statement: Delete) -> int:
        result = await self._session.execute(statement)
        return result.rowcount if isinstance(result, CursorResult) else 0


def _short(user_agent: str | None) -> str | None:
    return None if user_agent is None else user_agent[:MAX_USER_AGENT_CHARS]
