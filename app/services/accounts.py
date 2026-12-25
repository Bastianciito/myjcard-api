import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.auth.networks import Client
from app.domain.auth.passwords import PasswordHash, check_new_password
from app.domain.auth.usernames import check_new_username
from app.infra.repositories.accounts import Accounts, AuditEvent, Purged
from app.infra.repositories.starting_content import add_starting_content
from app.infra.timezones import current_time_zones
from app.services.clock import Clock

logger = structlog.get_logger()


class AccountError(RuntimeError):
    pass


class TimeZoneError(ValueError):
    pass


def check_time_zone(name: str) -> str:
    if name not in current_time_zones():
        raise TimeZoneError(
            "unknown or old time zone name: use the current one, "
            "for example America/Argentina/Buenos_Aires instead of America/Buenos_Aires"
        )
    return name


async def has_user(sessions: async_sessionmaker[AsyncSession]) -> bool:
    async with sessions() as session:
        return await Accounts(session).owner() is not None


async def create_user(
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    username: str,
    timezone: str,
    password: str,
) -> None:
    name = check_new_username(username)
    zone = check_time_zone(timezone)
    encoded = str(PasswordHash.create(check_new_password(password)))
    async with sessions.begin() as session:
        accounts = Accounts(session)
        try:
            user_id = await accounts.add_user(name, encoded, zone)
        except IntegrityError:
            raise AccountError("there is already a user") from None
        await add_starting_content(session, user_id)
        await accounts.record(AuditEvent.USER_CREATED, user_id, Client(), clock())
    logger.info("auth.user_created")


async def set_password(
    sessions: async_sessionmaker[AsyncSession], clock: Clock, password: str
) -> int:
    encoded = str(PasswordHash.create(check_new_password(password)))
    async with sessions.begin() as session:
        accounts = Accounts(session)
        user = await accounts.owner(lock=True)
        if user is None:
            raise AccountError("there is no user yet: run create-user")
        user.password_hash = encoded
        closed = await accounts.delete_sessions_of(user.id)
        await accounts.record(AuditEvent.PASSWORD_CHANGED, user.id, Client(), clock())
    logger.info("auth.password_changed", closed=closed)
    return closed


async def purge_expired(sessions: async_sessionmaker[AsyncSession], clock: Clock) -> Purged:
    async with sessions.begin() as session:
        purged = await Accounts(session).purge(clock())
    logger.info("auth.purged", opened=purged.sessions, audited=purged.audit_entries)
    return purged
