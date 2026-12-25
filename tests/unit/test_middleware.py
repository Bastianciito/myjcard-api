import asyncio
import io
from collections.abc import AsyncIterator, Callable
from uuid import UUID

import httpx
import pytest
import structlog
from app.api.context import bind_principal
from app.api.middleware import RequestContextMiddleware
from app.domain.principal import Principal
from app.infra.observability.logging import bind_request
from fastapi import APIRouter, Depends, FastAPI
from fastapi.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from tests.conftest import LOOPBACK_CLIENT, log_lines, serve

pytestmark = pytest.mark.anyio


async def test_ac7_non_http_scopes_pass_through_untouched() -> None:
    seen: list[str] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(scope["type"])

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        return None

    await RequestContextMiddleware(inner, bind_request=bind_request)(
        {"type": "lifespan"}, receive, send
    )

    assert seen == ["lifespan"]


async def test_ac7_failure_after_the_response_started_is_logged_and_propagated(
    app: FastAPI, client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    router = APIRouter()

    async def chunks() -> AsyncIterator[bytes]:
        yield b"partial"
        raise RuntimeError("stream broke")

    @router.get("/stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(chunks())

    app.include_router(router)

    with pytest.raises(RuntimeError, match="stream broke"):
        await client.get("/stream")

    events = {line["event"]: line for line in log_lines(log_stream)}
    assert "RuntimeError" in events["http.unhandled_exception"]["extra"]["exception"]
    assert events["http.request"]["http"]["status"] == 200


async def test_ac10_middleware_without_a_filter_logs_every_request(
    log_stream: io.StringIO, app: FastAPI
) -> None:
    bare = FastAPI()

    @bare.get("/api/v1/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    bare.add_middleware(RequestContextMiddleware, bind_request=bind_request)

    async with serve(bare, client=LOOPBACK_CLIENT) as http:
        await http.get("/api/v1/healthz")

    assert [
        line["http"]["route"] for line in log_lines(log_stream) if line["event"] == "http.request"
    ] == ["/api/v1/healthz"]


PRINCIPAL = Principal(UUID("0193f6c2-0000-7000-8000-000000000001"), "7Hq2")


async def identify_in_the_event_loop() -> None:
    bind_principal(PRINCIPAL)


def identify_in_a_worker_thread() -> None:
    bind_principal(PRINCIPAL)


@pytest.mark.parametrize("identify", [identify_in_the_event_loop, identify_in_a_worker_thread])
async def test_ac_wp008_the_principal_of_a_dependency_reaches_every_later_line(
    app: FastAPI,
    client: httpx.AsyncClient,
    log_stream: io.StringIO,
    identify: Callable[[], object],
) -> None:
    router = APIRouter()

    @router.get("/known", dependencies=[Depends(identify)])
    async def known() -> None:
        raise RuntimeError("after the principal")

    app.include_router(router)

    await client.get("/known")
    await client.get("/nowhere")

    lines = [line for line in log_lines(log_stream) if line["event"].startswith("http.")]
    assert [(line["event"], line.get("principal")) for line in lines] == [
        ("http.unhandled_exception", str(PRINCIPAL)),
        ("http.request", str(PRINCIPAL)),
        ("http.request", None),
    ]


async def test_ac_wp008_concurrent_requests_keep_their_own_principal(
    app: FastAPI, client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    principals = [Principal(UUID(int=number), "7Hq2") for number in range(1, 9)]
    everyone_is_known = asyncio.Barrier(len(principals))

    @app.get("/known/{number}")
    async def known(number: int) -> None:
        bind_principal(principals[number])
        await everyone_is_known.wait()
        structlog.get_logger().info("known.seen", number=number)

    async with asyncio.timeout(10):
        await asyncio.gather(*(client.get(f"/known/{number}") for number in range(len(principals))))

    lines = log_lines(log_stream)
    seen = {line["extra"]["number"]: line for line in lines if line["event"] == "known.seen"}
    finished = {
        line["request_id"]: line["principal"] for line in lines if line["event"] == "http.request"
    }
    assert {number: line["principal"] for number, line in seen.items()} == {
        number: str(principal) for number, principal in enumerate(principals)
    }
    assert finished == {line["request_id"]: line["principal"] for line in seen.values()}
    assert len(finished) == len(principals)
