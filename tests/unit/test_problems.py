import io
from typing import Annotated, cast

import httpx
import pytest
from app.api.problems import ProblemError
from fastapi import APIRouter, Body, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError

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

    @router.get("/structured/{kind}")
    async def structured(kind: str) -> None:
        details: dict[str, object] = {
            "dict": {"reason": "structured-secret"},
            "list": ["structured-secret"],
        }
        raise HTTPException(status_code=409, detail=details[kind])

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
    assert "RuntimeError" in failure["extra"]["exception"]
    assert "pw@" not in log_stream.getvalue()
    assert events["http.request"]["http"]["status"] == 500
    assert events["http.request"]["http"]["route"] == "/boom/{item}"


async def test_ac7_problem_error_rejects_unknown_status() -> None:
    with pytest.raises(ValueError, match="999"):
        ProblemError(999, "nonsense")


@pytest.mark.parametrize("kind", ["dict", "list"])
async def test_ac7_structured_http_exception_detail_is_a_problem_of_its_status(
    failing_client: httpx.AsyncClient, log_stream: io.StringIO, kind: str
) -> None:
    response = await failing_client.get(f"/structured/{kind}")

    assert response.status_code == 409
    body = response.json()
    assert_problem(dict(response.headers), body, 409)
    assert body["code"] == "conflict"
    assert "detail" not in body
    assert "structured-secret" not in response.text
    assert "structured-secret" not in log_stream.getvalue()


@pytest.mark.parametrize("status", [0, 99, 600, 999])
async def test_ac7_problem_error_rejects_statuses_outside_http(status: int) -> None:
    with pytest.raises(ValueError, match=str(status)):
        ProblemError(status, "nonsense")


async def test_ac_wp008_validation_errors_are_logged_by_type_and_loc_only(
    failing_client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    await failing_client.post("/echo", json={"count": "sensitive-input"})

    [line] = [line for line in log_lines(log_stream) if line["event"] == "http.validation_failed"]
    assert line["extra"] == {
        "count": 1,
        "errors": [{"type": "int_parsing", "loc": ["body", "count"]}],
    }
    assert "sensitive-input" not in log_stream.getvalue()


async def test_ac_wp008_an_invalid_response_is_logged_by_type_and_loc_only(
    app: FastAPI, client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    @app.get("/invalid-response")
    async def invalid_response() -> int:
        return cast("int", "card content")

    response = await client.get("/invalid-response")

    assert response.status_code == 500
    [line] = [line for line in log_lines(log_stream) if line["event"] == "http.unhandled_exception"]
    assert line["extra"]["exception"].endswith("[REDACTED] 1 errors: int_parsing at response")
    assert "card content" not in log_stream.getvalue()


async def test_ac_wp008_a_rejected_request_is_logged_within_its_limits(
    app: FastAPI, client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    leaky_name = f"postgres://user:{'NameLeak' * 10}@host"
    location: list[str | int] = [*(f"part{number}" for number in range(7)), "x" * 64, "part8"]
    details = [{"type": "missing", "loc": location, "msg": "Missing"} for _ in range(21)]
    details[0] = {"type": "missing", "loc": [leaky_name, 3], "msg": "Missing"}

    @app.get("/rejected")
    async def rejected() -> None:
        raise RequestValidationError(details)

    await client.get("/rejected")

    [line] = [line for line in log_lines(log_stream) if line["event"] == "http.validation_failed"]
    first, *others = line["extra"]["errors"]
    assert line["extra"]["count"] == 21
    assert first["loc"] == ["[TRUNCATED]", 3]
    assert [error["loc"] for error in others] == [location[:8]] * 19
    assert "NameLeak" not in log_stream.getvalue()


async def test_ac_wp008_long_names_from_the_client_do_not_fill_the_log(
    app: FastAPI, client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    @app.post("/numbers")
    async def numbers(values: dict[str, dict[str, int]]) -> None: ...

    @app.get("/invalid-numbers")
    async def invalid_numbers() -> dict[str, int]:
        return {f"{number}{'x' * 30_000}": cast("int", "text") for number in range(30)}

    body = {f"{number}{'x' * 30_000}": {"y" * 30_000: "text"} for number in range(30)}
    await client.post("/numbers", json=body)
    await client.get("/invalid-numbers")

    [line] = [line for line in log_lines(log_stream) if line["event"] == "http.validation_failed"]
    assert line["extra"]["count"] == 30
    assert len(line["extra"]["errors"]) == 20
    assert max(map(len, log_stream.getvalue().splitlines())) < 16_000
