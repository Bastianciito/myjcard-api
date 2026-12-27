import asyncio
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from app.domain.auth.passwords import PasswordHash
from app.infra.db.session import create_session_factory
from app.services import accounts
from app.services import seed as seed_service
from app.services.clock import utc_now
from app.services.decks import Deck, DeckService
from app.services.notes import prepare_note, store_note
from app.services.seed import Seeder, SeedError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests.integration.accounts import delete_accounts
from tests.integration.conftest import REPO_ROOT, DatabaseServer
from tests.integration.test_account_commands import COMMAND
from tests.integration.test_migrations import fetch
from tests.integration.test_server import server_environment

PLANTED = "SeedLeak1 long enough"
SEEDED = (
    "SELECT u.username::text, u.timezone, d.name::text, nlevel(d.path), p.name::text "
    "FROM app.decks d JOIN app.users u ON u.id = d.user_id "
    "LEFT JOIN app.decks p ON p.id = d.parent_id ORDER BY nlevel(d.path)"
)
COUNTS = (
    "SELECT (SELECT count(*) FROM app.users), (SELECT count(*) FROM app.decks), "
    "(SELECT count(*) FROM app.note_types), (SELECT count(*) FROM app.deck_presets), "
    "(SELECT count(*) FROM app.audit_log WHERE event = 'user.created')"
)


@pytest.fixture
def environment(migrated_database: DatabaseServer) -> Iterator[dict[str, str]]:
    owner = migrated_database.url("myjcard_owner")
    asyncio.run(delete_accounts(owner))
    environment = server_environment(MYJCARD_DATABASE_URL=migrated_database.url("myjcard_app"))
    for name in ("MYJCARD_PUBLIC_ORIGIN", "MYJCARD_MEDIA_ROOT", "MYJCARD_MEDIA_DELIVERY"):
        del environment[name]
    yield environment | {
        "PYTHONPATH": str(REPO_ROOT),
        "MYJCARD_ENV": "local",
        "MYJCARD_LOG_LEVEL": "info",
        "MYJCARD_SEED_PASSWORD": PLANTED,
        "LC_ALL": "C.UTF-8",
    }
    asyncio.run(delete_accounts(owner))


async def add_user(url: str) -> None:
    engine = create_async_engine(url)
    try:
        sessions = create_session_factory(engine)
        await accounts.create_user(sessions, utc_now, "someone", "UTC", PLANTED)
        async with sessions.begin() as session:
            await session.execute(text("DELETE FROM app.note_types WHERE name = 'Escucha'"))
    finally:
        await engine.dispose()


def seed(environment: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*COMMAND, "seed-dev"],
        check=False,
        env=environment,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
    )


def rows(database: DatabaseServer, statement: str) -> list[tuple[object, ...]]:
    return fetch(database.url("myjcard_owner"), statement)


def test_ac_wp106_seed_dev_makes_the_user_the_note_types_and_the_example_deck_once(
    environment: dict[str, str], migrated_database: DatabaseServer, tmp_path: Path
) -> None:
    first = seed(environment, tmp_path)

    assert first.returncode == 0, first.stderr
    assert first.stdout == "seed created\n"
    assert rows(migrated_database, SEEDED) == [
        ("dev@localhost", "UTC", "Ejemplo", 1, None),
        ("dev@localhost", "UTC", "Japonés", 2, "Ejemplo"),
    ]
    assert rows(migrated_database, COUNTS) == [(1, 2, 5, 1, 1)]
    [(encoded,)] = rows(migrated_database, "SELECT password_hash FROM app.users")
    assert PasswordHash.parse(str(encoded)).matches(PLANTED)

    second = seed(environment | {"MYJCARD_SEED_PASSWORD": ""}, tmp_path)

    assert second.returncode == 0, second.stderr
    assert second.stdout == "there is already a seed: nothing changed\n"
    assert rows(migrated_database, COUNTS) == [(1, 2, 5, 1, 1)]
    for result in (first, second):
        assert "SeedLeak" not in result.stdout + result.stderr


def test_ac_wp106_seed_dev_uses_the_user_that_exists_and_completes_what_is_missing(
    environment: dict[str, str], migrated_database: DatabaseServer, tmp_path: Path
) -> None:
    owner = migrated_database.url("myjcard_owner")
    asyncio.run(add_user(owner))
    del environment["MYJCARD_SEED_PASSWORD"]

    result = seed(environment, tmp_path)

    assert result.returncode == 0, result.stderr
    assert [row[0] for row in rows(migrated_database, SEEDED)] == ["someone", "someone"]
    assert rows(migrated_database, COUNTS) == [(1, 2, 5, 1, 1)]


@pytest.mark.parametrize("password", [None, "", "too short"])
def test_ac_wp106_seed_dev_needs_a_good_password_to_create_the_user(
    environment: dict[str, str],
    migrated_database: DatabaseServer,
    tmp_path: Path,
    password: str | None,
) -> None:
    del environment["MYJCARD_SEED_PASSWORD"]
    if password is not None:
        environment["MYJCARD_SEED_PASSWORD"] = password

    result = seed(environment, tmp_path)

    assert result.returncode == 1
    assert result.stderr.startswith("error: ")
    assert rows(migrated_database, COUNTS) == [(0, 0, 0, 0, 0)]


@pytest.mark.parametrize("env", ["ci", "prod"])
def test_ac_wp106_seed_dev_refuses_to_run_unless_the_environment_is_local(
    environment: dict[str, str], migrated_database: DatabaseServer, tmp_path: Path, env: str
) -> None:
    result = seed(environment | {"MYJCARD_ENV": env}, tmp_path)

    assert result.returncode == 1
    assert result.stderr == "error: seed-dev only runs with MYJCARD_ENV=local\n"
    assert rows(migrated_database, COUNTS) == [(0, 0, 0, 0, 0)]


@pytest.mark.anyio
async def test_ac_wp106_a_seed_that_stopped_half_way_is_finished_by_the_next_run(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeder = Seeder(session_factory, utc_now)
    await accounts.create_user(session_factory, utc_now, "someone", "UTC", PLANTED)
    async with session_factory.begin() as session:
        await session.execute(text("DELETE FROM app.note_types WHERE name = 'Escucha'"))

    async def broken(*_: object) -> None:
        raise ConnectionError

    with monkeypatch.context() as patched:
        patched.setattr(seed_service, "add_starting_note_type", broken)
        with pytest.raises(ConnectionError):
            await seeder.run(None)

    assert await seeder.run(None) is True
    assert await seeder.run(None) is False
    async with session_factory() as session:
        counted = await session.execute(
            text("SELECT (SELECT count(*) FROM app.decks), (SELECT count(*) FROM app.note_types)")
        )
    assert tuple(counted.one()) == (2, 5)


@pytest.mark.anyio
async def test_ac_wp106_a_seed_that_stopped_after_the_first_deck_is_finished_by_the_next_run(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeder = Seeder(session_factory, utc_now)
    await accounts.create_user(session_factory, utc_now, "someone", "UTC", PLANTED)
    create = DeckService.create

    async def only_first(
        decks: DeckService,
        user_id: UUID,
        name: str,
        parent_id: UUID | None,
        preset_id: UUID | None,
    ) -> Deck:
        if parent_id is not None:
            raise ConnectionError
        return await create(decks, user_id, name, parent_id, preset_id)

    with monkeypatch.context() as patched:
        patched.setattr(DeckService, "create", only_first)
        with pytest.raises(ConnectionError):
            await seeder.run(None)

    assert await seeder.run(None) is True
    async with session_factory() as session:
        names = await session.scalars(text("SELECT name::text FROM app.decks ORDER BY name"))
        assert list(names) == ["Ejemplo", "Japonés"]


def test_ac_wp106_seed_dev_with_the_example_environment_says_what_is_missing(
    environment: dict[str, str], migrated_database: DatabaseServer, tmp_path: Path
) -> None:
    example = (REPO_ROOT / ".env.example").read_text()
    [line] = [line for line in example.splitlines() if line.startswith("MYJCARD_SEED_PASSWORD")]
    assert line == "MYJCARD_SEED_PASSWORD="

    result = seed(environment | {"MYJCARD_SEED_PASSWORD": ""}, tmp_path)

    assert result.returncode == 1
    assert result.stderr == "error: set MYJCARD_SEED_PASSWORD to create the user\n"
    assert rows(migrated_database, COUNTS) == [(0, 0, 0, 0, 0)]


@pytest.mark.anyio
async def test_ac_wp106_seed_dev_adds_no_note_type_over_the_limit(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await accounts.create_user(session_factory, utc_now, "someone", "UTC", PLANTED)
    async with session_factory.begin() as session:
        await session.execute(text("DELETE FROM app.note_types WHERE name = 'Escucha'"))
        await session.execute(
            text(
                "INSERT INTO app.note_types (user_id, name, kind) SELECT u.id, 'own ' || n, "
                "'standard' FROM app.users u, generate_series(1, 96) n"
            )
        )

    with pytest.raises(SeedError, match="100"):
        await Seeder(session_factory, utc_now).run(None)

    async with session_factory() as session:
        assert await session.scalar(text("SELECT count(*) FROM app.note_types")) == 100


SEEDED_NOTES = (
    "SELECT d.name::text, t.name::text, n.sort_field, count(c.id) FROM app.notes n "
    "JOIN app.note_types t ON t.id = n.note_type_id JOIN app.cards c ON c.note_id = n.id "
    "JOIN app.decks d ON d.id = c.deck_id GROUP BY d.name, t.name, n.id ORDER BY n.id"
)


def test_ac_wp107_seed_dev_adds_its_notes_without_media_once(
    environment: dict[str, str], migrated_database: DatabaseServer, tmp_path: Path
) -> None:
    first = seed(environment, tmp_path)
    second = seed(environment, tmp_path)

    assert (first.returncode, second.returncode) == (0, 0), first.stderr + second.stderr
    assert second.stdout == "there is already a seed: nothing changed\n"
    notes = rows(migrated_database, SEEDED_NOTES)
    assert [(deck, note_type, cards) for deck, note_type, _, cards in notes] == [
        ("Japonés", "Básica", 1),
        ("Japonés", "Básica + inversa", 2),
        ("Japonés", "Básica + inversa opcional", 1),
        ("Japonés", "Cloze", 2),
    ]
    stored = str(rows(migrated_database, "SELECT fields FROM app.notes"))
    assert "media:" not in stored


@pytest.mark.anyio
async def test_ac_wp107_a_seed_stopped_half_way_adds_no_note_and_the_next_adds_all(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeder = Seeder(session_factory, utc_now)
    await accounts.create_user(session_factory, utc_now, "someone", "UTC", PLANTED)
    store = store_note
    made: list[int] = []

    async def only_two(*arguments: Any) -> Any:
        if len(made) == 2:
            raise ConnectionError
        made.append(1)
        return await store(*arguments)

    async def notes() -> int | None:
        async with session_factory() as session:
            counted: int | None = await session.scalar(text("SELECT count(*) FROM app.notes"))
        return counted

    with monkeypatch.context() as patched:
        patched.setattr(seed_service, "store_note", only_two)
        with pytest.raises(ConnectionError):
            await seeder.run(None)

    assert await notes() == 0
    assert await seeder.run(None) is True
    assert await notes() == 4


@pytest.mark.anyio
async def test_ac_wp107_a_seed_skips_the_notes_that_are_there(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    seeder = Seeder(session_factory, utc_now)
    await accounts.create_user(session_factory, utc_now, "someone", "UTC", PLANTED)
    await seeder.run(None)
    async with session_factory.begin() as session:
        await session.execute(text("DELETE FROM app.cards"))
        await session.execute(text("DELETE FROM app.notes WHERE sort_field IN ('猫', '犬')"))

    assert await seeder.run(None) is True
    assert await seeder.run(None) is False
    async with session_factory() as session:
        counted = await session.scalar(text("SELECT count(*) FROM app.notes"))
    assert counted == 4


@pytest.mark.anyio
async def test_ac_wp107_a_seed_whose_note_type_changed_says_so(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await accounts.create_user(session_factory, utc_now, "someone", "UTC", PLANTED)
    async with session_factory.begin() as session:
        await session.execute(
            text("UPDATE app.note_type_fields SET name = 'Front' WHERE name = 'Anverso'")
        )

    with pytest.raises(SeedError, match="Básica"):
        await Seeder(session_factory, utc_now).run(None)


@pytest.mark.anyio
async def test_ac_wp107_a_seed_says_that_a_note_type_changed_while_it_ran(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    await accounts.create_user(session_factory, utc_now, "someone", "UTC", PLANTED)
    prepare = prepare_note

    async def then_the_type_changes(*arguments: Any) -> Any:
        prepared = await prepare(*arguments)
        async with session_factory.begin() as session:
            await session.execute(text("UPDATE app.note_types SET version = version + 1"))
        return prepared

    monkeypatch.setattr(seed_service, "prepare_note", then_the_type_changes)

    with pytest.raises(SeedError, match="changed while the seed ran"):
        await Seeder(session_factory, utc_now).run(None)
