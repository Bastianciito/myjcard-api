import httpx
import pytest

pytestmark = pytest.mark.anyio


async def test_ac6_healthz_answers_ok_without_auth(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_ac6_readyz_is_a_503_problem_when_the_database_is_unreachable(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/api/v1/readyz")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "database_unavailable"
    assert body["status"] == 503
    assert body["instance"] == f"urn:uuid:{response.headers['X-Request-ID']}"
