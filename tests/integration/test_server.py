import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from tests.conftest import LOCAL_ENVIRONMENT

REPO_ROOT = Path(__file__).resolve().parents[2]
STARTUP_TIMEOUT_SECONDS = 20


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def server_environment(**overrides: str) -> dict[str, str]:
    base = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("MYJCARD_", "OTEL_"))
    }
    return {**base, **LOCAL_ENVIRONMENT, **overrides}


def uvicorn(port: int, environment: dict[str, str], cwd: Path) -> subprocess.Popen[str]:
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:create_app",
        "--factory",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--workers",
        "1",
    ]
    return subprocess.Popen(
        command,
        cwd=cwd,
        env={**environment, "PYTHONPATH": str(REPO_ROOT)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def wait_for_healthz(port: int, process: subprocess.Popen[str]) -> httpx.Response:
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline and process.poll() is None:
        try:
            return httpx.get(f"http://127.0.0.1:{port}/api/v1/healthz", timeout=1)
        except httpx.TransportError:
            time.sleep(0.2)
    raise AssertionError("uvicorn did not serve /api/v1/healthz")


TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


def request_events(output: str) -> list[dict[str, object]]:
    lines = [json.loads(line) for line in output.splitlines() if line.strip()]
    return [line for line in lines if line["event"] == "http.request"]


def test_ac2_uvicorn_serves_the_factory_and_logs_json_lines(tmp_path: Path) -> None:
    port = free_port()
    process = uvicorn(port, server_environment(), tmp_path)
    try:
        wait_for_healthz(port, process)
        response = httpx.get(
            f"http://127.0.0.1:{port}/api/v1/healthz",
            headers={"traceparent": TRACEPARENT},
            timeout=1,
        )
    finally:
        process.terminate()
        output, _ = process.communicate(timeout=STARTUP_TIMEOUT_SECONDS)

    assert response.status_code == 200
    lines = [json.loads(line) for line in output.splitlines() if line.strip()]
    events = [line["event"] for line in lines]
    assert "app.started" in events
    assert "http.request" in events
    assert all(line["service"] == "myjcard-api" for line in lines)
    assert "dev_app" not in output


def test_ac3_uvicorn_refuses_to_start_without_required_variables(tmp_path: Path) -> None:
    environment = server_environment(MYJCARD_DATABASE_URL="mysql://u:leaked-secret@h/db")
    del environment["MYJCARD_PUBLIC_ORIGIN"]

    process = uvicorn(free_port(), environment, tmp_path)
    output, _ = process.communicate(timeout=STARTUP_TIMEOUT_SECONDS)

    assert process.returncode != 0
    assert "MYJCARD_PUBLIC_ORIGIN (missing)" in output
    assert "MYJCARD_DATABASE_URL" in output
    assert "leaked-secret" not in output


def test_ac10_container_probe_over_a_real_socket_is_not_logged(tmp_path: Path) -> None:
    port = free_port()
    process = uvicorn(port, server_environment(), tmp_path)
    try:
        probe = wait_for_healthz(port, process)
        traced = httpx.get(
            f"http://127.0.0.1:{port}/api/v1/healthz",
            headers={"traceparent": TRACEPARENT},
            timeout=1,
        )
    finally:
        process.terminate()
        output, _ = process.communicate(timeout=STARTUP_TIMEOUT_SECONDS)

    assert probe.status_code == 200
    assert traced.status_code == 200
    [logged] = request_events(output)
    assert logged["request_id"] == traced.headers["X-Request-ID"]
