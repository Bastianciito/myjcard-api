import io
from typing import Annotated
from uuid import UUID

import httpx
import pytest
from app.api.v1.params import EntityId, PageLimit
from fastapi import APIRouter, Depends, FastAPI

from tests.conftest import log_lines

pytestmark = pytest.mark.anyio


class DatabaseSpy:
    def __init__(self) -> None:
        self.bound: list[object] = []

    def lookup(self, entity_id: EntityId) -> UUID:
        self.bound.append(entity_id)
        return entity_id


@pytest.fixture
def spy(app: FastAPI) -> DatabaseSpy:
    database = DatabaseSpy()
    router = APIRouter()

    @router.get("/probe/{entity_id}")
    async def probe(
        entity: Annotated[UUID, Depends(database.lookup)], limit: PageLimit = 50
    ) -> dict[str, object]:
        database.bound.append(limit)
        return {"entity_id": str(entity), "limit": limit}

    app.include_router(router)
    return database


VALID_ID = "0193f6c2-aaaa-7bbb-8ccc-1234567890ab"


@pytest.mark.parametrize(
    "path",
    ["/probe/not-a-uuid", f"/probe/{VALID_ID}' OR '1'='1", "/probe/1", f"/probe/{VALID_ID}00"],
)
async def test_ac13_malformed_uuid_is_a_422_problem_before_any_database_call(
    client: httpx.AsyncClient, spy: DatabaseSpy, log_stream: io.StringIO, path: str
) -> None:
    response = await client.get(path)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "validation_error"
    assert spy.bound == []
    assert "not-a-uuid" not in log_stream.getvalue()
    assert "'1'='1" not in log_stream.getvalue()


@pytest.mark.parametrize("limit", ["ten", "0", "201", "1.5", "1e3"])
async def test_ac13_malformed_integer_query_is_a_422_problem_and_never_bound_as_text(
    client: httpx.AsyncClient, spy: DatabaseSpy, limit: str
) -> None:
    response = await client.get(f"/probe/{VALID_ID}", params={"limit": limit})

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    assert spy.bound == [UUID(VALID_ID)]


async def test_ac13_well_typed_values_reach_the_handler_as_python_types(
    client: httpx.AsyncClient, spy: DatabaseSpy, log_stream: io.StringIO
) -> None:
    response = await client.get("/probe/0193F6C2-AAAA-7BBB-8CCC-1234567890AB?limit=200")

    assert response.status_code == 200
    assert response.json() == {"entity_id": "0193f6c2-aaaa-7bbb-8ccc-1234567890ab", "limit": 200}
    assert spy.bound == [UUID("0193f6c2-aaaa-7bbb-8ccc-1234567890ab"), 200]
    [line] = [line for line in log_lines(log_stream) if line["event"] == "http.request"]
    assert line["http"]["route"] == "/probe/{entity_id}"
