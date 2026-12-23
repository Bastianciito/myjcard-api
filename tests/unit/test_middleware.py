import io
from collections.abc import AsyncIterator

import httpx
import pytest
from app.api.middleware import RequestContextMiddleware
from fastapi import APIRouter, FastAPI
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

    await RequestContextMiddleware(inner)({"type": "lifespan"}, receive, send)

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

    bare.add_middleware(RequestContextMiddleware)

    async with serve(bare, client=LOOPBACK_CLIENT) as http:
        await http.get("/api/v1/healthz")

    assert [
        line["http"]["route"] for line in log_lines(log_stream) if line["event"] == "http.request"
    ] == ["/api/v1/healthz"]
