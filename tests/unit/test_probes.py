import io
from typing import Any

import pytest
from app.infra.observability.probes import is_container_probe, is_container_probe_request
from fastapi import FastAPI

from tests.conftest import LOOPBACK_CLIENT, NETWORK_CLIENT, log_lines, serve

pytestmark = pytest.mark.anyio

TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


def requests_logged(stream: io.StringIO) -> list[dict[str, Any]]:
    return [line for line in log_lines(stream) if line["event"] == "http.request"]


async def test_ac10_container_probe_emits_no_request_log_line(
    app: FastAPI, log_stream: io.StringIO
) -> None:
    async with serve(app, client=LOOPBACK_CLIENT) as http:
        response = await http.get("/api/v1/healthz")

    assert response.status_code == 200
    assert response.headers["X-Request-ID"]
    assert requests_logged(log_stream) == []


async def test_ac10_network_healthz_request_is_logged(
    app: FastAPI, log_stream: io.StringIO
) -> None:
    async with serve(app, client=NETWORK_CLIENT) as http:
        await http.get("/api/v1/healthz")

    [line] = requests_logged(log_stream)
    assert line["http"] == {
        "method": "GET",
        "route": "/api/v1/healthz",
        "status": 200,
        "duration_ms": line["http"]["duration_ms"],
    }


async def test_ac10_loopback_healthz_with_traceparent_is_logged(
    app: FastAPI, log_stream: io.StringIO
) -> None:
    async with serve(app, client=LOOPBACK_CLIENT) as http:
        await http.get("/api/v1/healthz", headers={"traceparent": TRACEPARENT})

    assert len(requests_logged(log_stream)) == 1


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/api/v1/readyz"), ("GET", "/missing"), ("POST", "/api/v1/healthz")],
)
async def test_ac10_other_loopback_requests_are_logged(
    app: FastAPI, log_stream: io.StringIO, method: str, path: str
) -> None:
    async with serve(app, client=LOOPBACK_CLIENT) as http:
        await http.request(method, path)

    assert len(requests_logged(log_stream)) == 1


@pytest.mark.parametrize(
    ("method", "path", "host", "traced", "expected"),
    [
        ("GET", "/api/v1/healthz", "127.0.0.1", False, True),
        ("GET", "/api/v1/healthz", "127.0.0.2", False, True),
        ("GET", "/api/v1/healthz", "::1", False, True),
        ("GET", "/api/v1/healthz", "127.0.0.1", True, False),
        ("GET", "/api/v1/healthz", "172.18.0.4", False, False),
        ("GET", "/api/v1/healthz", "localhost", False, False),
        ("GET", "/api/v1/healthz", None, False, False),
        ("HEAD", "/api/v1/healthz", "127.0.0.1", False, False),
        ("GET", "/api/v1/healthz/", "127.0.0.1", False, False),
        ("GET", "/api/v1/readyz", "127.0.0.1", False, False),
    ],
)
def test_ac10_only_an_untraced_loopback_get_of_healthz_is_a_container_probe(
    method: str, path: str, host: str | None, *, traced: bool, expected: bool
) -> None:
    assert is_container_probe(method, path, host, traced=traced) is expected


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ([], True),
        ([(b"traceparent", TRACEPARENT.encode())], False),
        ([(b"traceparent", b"00-garbage")], True),
        ([(b"traceparent", b"00-00000000000000000000000000000000-00f067aa0ba902b7-01")], True),
    ],
    ids=["none", "valid", "malformed", "zero_trace_id"],
)
def test_ac10_only_a_valid_traceparent_counts_as_trace_context(
    headers: list[tuple[bytes, bytes]], *, expected: bool
) -> None:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/healthz",
        "client": LOOPBACK_CLIENT,
        "headers": headers,
    }

    assert is_container_probe_request(scope) is expected


def test_ac10_scope_without_client_is_not_a_container_probe() -> None:
    scope = {"type": "http", "method": "GET", "path": "/api/v1/healthz", "headers": []}

    assert is_container_probe_request(scope) is False
