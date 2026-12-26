import asyncio
import sys
from collections.abc import Awaitable, Callable
from getpass import getpass

import typer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import SettingsError, load_job_settings
from app.domain.auth.passwords import PasswordPolicyError, check_new_password
from app.domain.auth.usernames import UsernameError, check_new_username
from app.domain.refusals import Refusal
from app.infra.db.engine import create_job_engine
from app.infra.db.session import create_session_factory
from app.infra.observability.logging import LogConfig, configure_logging
from app.services import accounts
from app.services.clock import utc_now
from app.services.seed import Seeder, SeedError
from app.version import SERVICE_NAME, SERVICE_VERSION

type Sessions = async_sessionmaker[AsyncSession]

EXPECTED_ERRORS = (
    SettingsError,
    accounts.AccountError,
    accounts.TimeZoneError,
    SeedError,
    PasswordPolicyError,
    UsernameError,
    Refusal,
)

app = typer.Typer(
    name="myjcard-jobs",
    help="myjcard-jobs: scheduled maintenance commands of myjcard.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)


class NotInteractiveError(RuntimeError):
    pass


async def _with_sessions[Result](
    url: str, action: Callable[[Sessions], Awaitable[Result]]
) -> Result:
    engine = create_job_engine(url)
    try:
        return await action(create_session_factory(engine))
    finally:
        await engine.dispose()


def _run[Result](action: Callable[[Sessions], Awaitable[Result]]) -> Result:
    settings = load_job_settings()
    configure_logging(
        LogConfig(
            service=SERVICE_NAME,
            version=SERVICE_VERSION,
            env=settings.env,
            level=settings.log_level,
        ),
        stream=sys.stderr,
    )
    return asyncio.run(_with_sessions(settings.database_url.get_secret_value(), action))


def _guarded(command: Callable[[], None]) -> None:
    try:
        command()
    except (*EXPECTED_ERRORS, NotInteractiveError) as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1) from None


def _require_terminal() -> None:
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise NotInteractiveError("this command asks for a password and needs a terminal")


def _ask_password() -> str:
    password = check_new_password(getpass("Password: "))
    if check_new_password(getpass("Repeat the password: ")) != password:
        raise PasswordPolicyError("the two passwords are different")
    return password


@app.callback()
def main() -> None:
    return None


@app.command("create-user", help="Create the only user. Asks for everything in the terminal.")
def create_user() -> None:
    def command() -> None:
        _require_terminal()
        if _run(accounts.has_user):
            raise accounts.AccountError("there is already a user")
        username = check_new_username(input("Username: "))
        timezone = accounts.check_time_zone(input("Time zone, for example America/Santiago: "))
        password = _ask_password()
        _run(lambda open_: accounts.create_user(open_, utc_now, username, timezone, password))
        typer.echo("user created")

    _guarded(command)


@app.command("set-password", help="Change the password and close every session.")
def set_password() -> None:
    def command() -> None:
        _require_terminal()
        if not _run(accounts.has_user):
            raise accounts.AccountError("there is no user yet: run create-user")
        password = _ask_password()
        closed = _run(lambda open_: accounts.set_password(open_, utc_now, password))
        typer.echo(f"password changed, sessions closed: {closed}")

    _guarded(command)


@app.command("purge-sessions", help="Delete ended sessions and old entries of the access log.")
def purge_sessions() -> None:
    def command() -> None:
        _run(lambda open_: accounts.purge_expired(open_, utc_now))

    _guarded(command)


@app.command("seed-dev", help="Make the development user and an example deck. Only in local.")
def seed_dev() -> None:
    def command() -> None:
        settings = load_job_settings()
        if settings.env != "local":
            raise SeedError("seed-dev only runs with MYJCARD_ENV=local")
        secret = settings.seed_password
        password = None if secret is None else secret.get_secret_value()
        created = _run(lambda open_: Seeder(open_, utc_now).run(password))
        typer.echo("seed created" if created else "there is already a seed: nothing changed")

    _guarded(command)
