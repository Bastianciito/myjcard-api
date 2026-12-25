import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime

import pytest
from alembic import command
from app.infra.db.study_models import DeckRow
from app.services import accounts
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from tests.integration.accounts import PLANTED, USERNAME, delete_accounts
from tests.integration.conftest import DatabaseServer, alembic_config
from tests.integration.study_rows import StudyRows
from tests.integration.test_migrations import fetch

BEFORE = "4c1f0b7e92ad"
NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
EXISTING_ROWS = (
    "INSERT INTO app.users (username, password_hash, timezone, day_start_hour) "
    "VALUES ('Bastián', 'kept', 'America/Santiago', 5)",
    "INSERT INTO app.sessions (user_id, id_sha256, created_at, last_seen_at, expires_at) "
    "SELECT id, sha256('open'), now(), now(), now() FROM app.users",
    "INSERT INTO app.audit_log (user_id, event, created_at) "
    "SELECT id, 'login.succeeded', now() FROM app.users",
)
OLD_ROWS = (
    "SELECT *, xmin::text FROM app.users",
    "SELECT *, xmin::text FROM app.sessions",
    "SELECT *, xmin::text FROM app.audit_log",
)
OLD_TABLES = {"users", "sessions", "audit_log", "alembic_version"}
PRESETS = (
    "SELECT name::text, algorithm, options::text, desired_retention, is_default, "
    "active_param_set_id, version FROM app.deck_presets ORDER BY id"
)
NOTE_TYPES = (
    "SELECT name::text, kind, css, allow_duplicates, version, "
    "(SELECT json_agg(json_build_array(ord, name) ORDER BY f.id)::text "
    "FROM app.note_type_fields f WHERE f.note_type_id = t.id), "
    "(SELECT json_agg(json_build_array(ord, name, front, back) ORDER BY p.id)::text "
    "FROM app.note_type_templates p WHERE p.note_type_id = t.id) "
    "FROM app.note_types t ORDER BY id"
)
SCHEMA_PARTS = (
    "SELECT attrelid::regclass::text, attname, format_type(atttypid, atttypmod), attnotnull, "
    "attgenerated::text, pg_get_expr(adbin, adrelid) FROM pg_attribute "
    "JOIN pg_class c ON c.oid = attrelid AND c.relkind = 'r' "
    "LEFT JOIN pg_attrdef ON adrelid = attrelid AND adnum = attnum "
    "WHERE c.relnamespace = 'app'::regnamespace AND attnum > 0 AND NOT attisdropped",
    "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint "
    "WHERE connamespace = 'app'::regnamespace AND contype <> 't'",
    "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'app'",
)


@pytest.fixture
def owner(migrations_environment: DatabaseServer) -> Iterator[str]:
    url = migrations_environment.url("myjcard_owner")
    command.upgrade(alembic_config(), "head")
    asyncio.run(delete_accounts(url))
    yield url
    command.upgrade(alembic_config(), "head")
    asyncio.run(delete_accounts(url))


def in_transaction(url: str, action: Callable[[AsyncConnection], Awaitable[object]]) -> None:
    async def run() -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                await action(connection)
        finally:
            await engine.dispose()

    asyncio.run(run())


def run_each(url: str, *statements: str) -> None:
    async def run(connection: AsyncConnection) -> None:
        for statement in statements:
            await connection.execute(text(statement))

    in_transaction(url, run)


def create_user(url: str) -> None:
    async def run() -> None:
        engine = create_async_engine(url)
        try:
            sessions = async_sessionmaker(engine)
            await accounts.create_user(sessions, lambda: NOW, USERNAME, "America/Santiago", PLANTED)
        finally:
            await engine.dispose()

    asyncio.run(run())


def schema(url: str) -> list[set[tuple[object, ...]]]:
    parts = [fetch(url, statement) for statement in SCHEMA_PARTS]
    return [{row for row in part if "alembic_version" not in str(row[0])} for part in parts]


def test_ac_wp101_the_migrations_build_exactly_what_the_models_declare(owner: str) -> None:
    metadata = DeckRow.metadata
    command.downgrade(alembic_config(), "base")
    in_transaction(owner, lambda connection: connection.run_sync(metadata.create_all))
    try:
        declared = schema(owner)
    finally:
        in_transaction(owner, lambda connection: connection.run_sync(metadata.drop_all))
    command.upgrade(alembic_config(), "head")

    for declared_part, migrated_part in zip(declared, schema(owner), strict=True):
        assert declared_part
        assert migrated_part == declared_part


def test_ac_wp101_the_upgrade_gives_an_existing_user_what_create_user_writes(
    owner: str, migrations_environment: DatabaseServer
) -> None:
    app = migrations_environment.url("myjcard_app")
    command.downgrade(alembic_config(), BEFORE)
    run_each(app, *EXISTING_ROWS)
    before = [fetch(app, statement) for statement in OLD_ROWS]

    command.upgrade(alembic_config(), "head")

    assert [fetch(app, statement) for statement in OLD_ROWS] == before
    migrated = fetch(app, PRESETS), fetch(app, NOTE_TYPES)
    owners = "SELECT user_id FROM app.deck_presets UNION ALL SELECT user_id FROM app.note_types"
    assert {row[0] for row in fetch(app, owners)} == {before[0][0][0]}

    asyncio.run(delete_accounts(owner))
    create_user(app)

    assert (fetch(app, PRESETS), fetch(app, NOTE_TYPES)) == migrated
    assert [len(part) for part in migrated] == [1, 5]


def test_ac_wp101_the_upgrade_without_a_user_adds_no_rows(
    owner: str, migrations_environment: DatabaseServer
) -> None:
    command.downgrade(alembic_config(), BEFORE)
    command.upgrade(alembic_config(), "head")

    assert (fetch(owner, PRESETS), fetch(owner, NOTE_TYPES)) == ([], [])


def test_ac_wp101_the_app_role_uses_every_table_after_a_release_migrates(
    owner: str, migrations_environment: DatabaseServer
) -> None:
    app = migrations_environment.url("myjcard_app")
    command.downgrade(alembic_config(), BEFORE)
    run_each(app, *EXISTING_ROWS)
    command.upgrade(alembic_config(), "head")
    [(user_id,)] = fetch(app, "SELECT id FROM app.users")

    async def use(connection: AsyncConnection) -> None:
        async with AsyncSession(connection) as session:
            await StudyRows(session, user_id).add_chain()  # type: ignore[arg-type]

    in_transaction(app, use)
    run_each(
        app,
        "UPDATE app.cards SET version = version + 1",
        "UPDATE app.note_types SET allow_duplicates = true",
        "DELETE FROM app.notes",
        "DELETE FROM app.decks",
    )

    left = "SELECT count(*) FROM app.cards UNION ALL SELECT count(*) FROM app.review_logs"
    assert fetch(app, left) == [(0,), (0,)]


def test_ac_wp101_the_downgrade_takes_the_new_tables_and_leaves_the_account(
    owner: str, migrations_environment: DatabaseServer
) -> None:
    create_user(migrations_environment.url("myjcard_app"))

    command.downgrade(alembic_config(), BEFORE)

    assert fetch(owner, "SELECT username::text FROM app.users") == [(USERNAME,)]
    tables = fetch(owner, "SELECT tablename::text FROM pg_tables WHERE schemaname = 'app'")
    assert {table for (table,) in tables} == OLD_TABLES
