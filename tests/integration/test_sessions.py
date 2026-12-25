from collections.abc import AsyncIterator

import pytest
from app import main
from app.api.v1.dependencies import Session
from app.config import Settings
from app.infra.db.session import create_session_factory
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from tests.conftest import serve
from tests.integration.conftest import DatabaseServer, rolled_back_sessions

pytestmark = pytest.mark.anyio

INSERT = text("INSERT INTO app.rollback_probe (id) VALUES (:id)")
COUNT = text("SELECT count(*) FROM app.rollback_probe")


@pytest.fixture
async def owner_engine(migrated_database: DatabaseServer) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(
        migrated_database.url("myjcard_owner"),
        connect_args={"server_settings": {"lock_timeout": "5s"}},
    )
    async with engine.begin() as connection:
        await connection.execute(text("CREATE TABLE app.rollback_probe (id integer PRIMARY KEY)"))
    try:
        yield engine
    finally:
        async with engine.begin() as connection:
            await connection.execute(text("DROP TABLE app.rollback_probe"))
        await engine.dispose()


async def rows(sessions: async_sessionmaker[AsyncSession] | AsyncEngine) -> int:
    async with sessions.begin() as connection:
        return int((await connection.execute(COUNT)).scalar_one())


def add_insert_route(app: FastAPI, *, commit: bool = True) -> None:
    @app.post("/probe")
    async def probe(session: Session) -> None:
        await session.execute(INSERT, {"id": 1})
        if commit:
            await session.commit()


async def test_ac_wp008_what_a_test_commits_is_rolled_back(
    migrated_database: DatabaseServer, owner_engine: AsyncEngine
) -> None:
    async with rolled_back_sessions(migrated_database.url("myjcard_app")) as sessions:
        async with sessions.begin() as session:
            await session.execute(INSERT, {"id": 1})
        with pytest.raises(IntegrityError):
            async with sessions.begin() as session:
                await session.execute(INSERT, {"id": 1})
        assert await rows(sessions) == 1

    assert await rows(owner_engine) == 0


async def test_ac_wp008_the_app_uses_the_transaction_of_the_test(
    owner_engine: AsyncEngine,
    database_app: FastAPI,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    add_insert_route(database_app)

    async with serve(database_app) as http:
        response = await http.post("/probe")

    assert response.status_code == 200
    assert await rows(session_factory) == 1
    assert await rows(owner_engine) == 0


@pytest.mark.parametrize(("commit", "expected"), [(True, 1), (False, 0)])
async def test_ac_wp008_the_session_dependency_keeps_only_what_was_committed(
    settings: Settings,
    migrated_database: DatabaseServer,
    owner_engine: AsyncEngine,
    commit: bool,  # noqa: FBT001
    expected: int,
) -> None:
    url = type(settings.database_url)(migrated_database.url("myjcard_app"))
    app = main.create_app(settings.model_copy(update={"database_url": url}))
    add_insert_route(app, commit=commit)

    async with serve(app) as http:
        response = await http.post("/probe")

    assert response.status_code == 200
    assert await rows(owner_engine) == expected


async def test_ac_wp008_the_session_dependency_needs_a_configured_app(
    settings: Settings,
) -> None:
    app = main.create_app(settings)
    assert isinstance(app.state.session_factory, async_sessionmaker)
    assert create_session_factory(app.state.engine).kw["expire_on_commit"] is False
    app.state.session_factory = None
    add_insert_route(app)

    async with serve(app) as http:
        assert (await http.post("/probe")).status_code == 500
