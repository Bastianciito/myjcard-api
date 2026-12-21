import io
from typing import Annotated

import httpx
import pytest
from app.api.problems import ProblemError
from fastapi import APIRouter, Body, FastAPI

from tests.conftest import log_lines

pytestmark = pytest.mark.anyio

PROBLEM = "application/problem+json"


@pytest.fixture
def failing_client(app: FastAPI, client: httpx.AsyncClient) -> httpx.AsyncClient:
    router = APIRouter()

    @router.get("/boom/{item}")
    async def boom(item: str) -> None:
        raise RuntimeError(f"internal detail {item} postgresql://u:pw@h/db")

    @router.get("/conflict")
    async def conflict() -> None:
        raise ProblemError(409, "duplicate_note", "A note with this content already exists.")

    @router.post("/echo")
    async def echo(count: Annotated[int, Body(embed=True)]) -> int:
        return count

    app.include_router(router)
    return client


def assert_problem(response_headers: dict[str, str], body: dict[str, object], status: int) -> None:
    assert response_headers["content-type"] == PROBLEM
    assert body["status"] == status
    assert body["type"] == "about:blank"
    assert body["instance"] == f"urn:uuid:{response_headers['x-request-id']}"


async def test_ac7_unknown_route_is_a_not_found_problem(client: httpx.AsyncClient) -> None:
    response = await client.get("/nowhere")

    assert response.status_code == 404
    body = response.json()
    assert_problem(dict(response.headers), body, 404)
    assert body["code"] == "not_found"
    assert body["title"] == "Not Found"
    assert "detail" not in body


async def test_ac7_wrong_method_is_a_method_not_allowed_problem(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/healthz")

    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"
    assert response.headers["allow"] == "GET"


async def test_ac7_validation_errors_are_problems_without_echoing_input(
    failing_client: httpx.AsyncClient,
) -> None:
    response = await failing_client.post("/echo", json={"count": "sensitive-input"})

    assert response.status_code == 422
    body = response.json()
    assert_problem(dict(response.headers), body, 422)
    assert body["code"] == "validation_error"
    assert body["errors"] == [
        {"loc": ["body", "count"], "msg": body["errors"][0]["msg"], "type": "int_parsing"}
    ]
    assert "sensitive-input" not in response.text


async def test_ac7_malformed_json_body_is_a_validation_problem(
    failing_client: httpx.AsyncClient,
) -> None:
    response = await failing_client.post(
        "/echo", content=b"{not json", headers={"content-type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


async def test_ac7_problem_error_keeps_its_stable_code(failing_client: httpx.AsyncClient) -> None:
    response = await failing_client.get("/conflict")

    assert response.status_code == 409
    body = response.json()
    assert_problem(dict(response.headers), body, 409)
    assert body["code"] == "duplicate_note"
    assert body["title"] == "Conflict"
    assert body["detail"] == "A note with this content already exists."


async def test_ac7_unhandled_exception_is_an_opaque_internal_error(
    failing_client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    response = await failing_client.get("/boom/abc")

    assert response.status_code == 500
    body = response.json()
    assert_problem(dict(response.headers), body, 500)
    assert body["code"] == "internal_error"
    assert "detail" not in body
    assert "internal detail" not in response.text
    assert "Traceback" not in response.text
    events = {line["event"]: line for line in log_lines(log_stream)}
    failure = events["http.unhandled_exception"]
    assert failure["request_id"] == response.headers["x-request-id"]
    assert "RuntimeError" in failure["exception"]
    assert "pw@" not in log_stream.getvalue()
    assert events["http.request"]["http"]["status"] == 500
    assert events["http.request"]["http"]["route"] == "/boom/{item}"


async def test_ac7_problem_error_rejects_unknown_status() -> None:
    with pytest.raises(ValueError, match="999"):
        ProblemError(999, "nonsense")
