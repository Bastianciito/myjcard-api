from collections.abc import AsyncIterator

import pytest
from app.domain.refusals import Refusal, RefusalKind
from app.services.refusing import refusing
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.conftest import DatabaseServer, rolled_back_sessions

pytestmark = pytest.mark.anyio


@pytest.fixture
async def owner_sessions(
    migrated_database: DatabaseServer,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with rolled_back_sessions(migrated_database.url("myjcard_owner")) as sessions:
        yield sessions


TABLES = (
    "CREATE TABLE app.refusal_parent "
    "(id int PRIMARY KEY, size int CONSTRAINT refusal_size CHECK (size > 0))",
    "CREATE TABLE app.refusal_restricted (id int REFERENCES app.refusal_parent ON DELETE RESTRICT)",
    "CREATE TABLE app.refusal_child (id int REFERENCES app.refusal_parent)",
    "INSERT INTO app.refusal_parent VALUES (1, 1)",
)


async def refused_by_the_database(
    sessions: async_sessionmaker[AsyncSession], *statements: str
) -> None:
    with refusing({}):
        async with sessions.begin() as session:
            for statement in (*TABLES, *statements):
                await session.execute(text(statement))


@pytest.mark.parametrize(
    ("statements", "kind", "code"),
    [
        (["INSERT INTO app.refusal_parent VALUES (1, 1)"], RefusalKind.CONFLICT, "conflict"),
        (["INSERT INTO app.refusal_child VALUES (2)"], RefusalKind.CONFLICT, "conflict"),
        (
            [
                "INSERT INTO app.refusal_restricted VALUES (1)",
                "DELETE FROM app.refusal_parent",
            ],
            RefusalKind.CONFLICT,
            "conflict",
        ),
        (
            ["INSERT INTO app.refusal_parent VALUES (2, 0)"],
            RefusalKind.INVALID,
            "validation_error",
        ),
    ],
)
async def test_ac_wp106_a_database_refusal_that_no_service_names_is_still_answered(
    owner_sessions: async_sessionmaker[AsyncSession],
    statements: list[str],
    kind: RefusalKind,
    code: str,
) -> None:
    with pytest.raises(Refusal) as refused:
        await refused_by_the_database(owner_sessions, *statements)

    assert (refused.value.kind, refused.value.code) == (kind, code)


async def test_ac_wp106_another_database_refusal_is_left_as_it_is(
    owner_sessions: async_sessionmaker[AsyncSession],
) -> None:
    with pytest.raises(IntegrityError):
        await refused_by_the_database(
            owner_sessions, "INSERT INTO app.refusal_parent VALUES (NULL, 1)"
        )
