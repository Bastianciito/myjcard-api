import io
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from app import main
from app.config import Settings
from app.infra.observability import logging as observability_logging
from fastapi import FastAPI

LOCAL_ENVIRONMENT = {
    "MYJCARD_ENV": "local",
    "MYJCARD_DATABASE_URL": "postgresql+asyncpg://myjcard_app:dev_app@127.0.0.1:1/myjcard",
    "MYJCARD_PUBLIC_ORIGIN": "https://localhost:3000",
    "MYJCARD_MEDIA_ROOT": "./var/media",
    "MYJCARD_MEDIA_DELIVERY": "direct",
    "MYJCARD_LOG_LEVEL": "debug",
    "OTEL_SDK_DISABLED": "true",
}
NETWORK_CLIENT = ("192.0.2.10", 51234)
LOOPBACK_CLIENT = ("127.0.0.1", 51234)


@pytest.fixture(autouse=True)
def hooks_of_pytest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observability_logging, "log_what_python_prints", lambda: None)


@pytest.fixture
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for name in list(os.environ):
        if name.startswith(("MYJCARD_", "OTEL_", "FORWARDED_")):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def local_environment(isolated_environment: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, value in LOCAL_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    return isolated_environment


@pytest.fixture
def settings(local_environment: Path) -> Settings:
    return Settings(_env_file=None, _secrets_dir=None)


@pytest.fixture
def log_stream(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    stream = io.StringIO()
    original = observability_logging.configure_logging

    def capture(config: observability_logging.LogConfig, stream_: object = None) -> None:
        original(config, stream=stream)

    monkeypatch.setattr(main, "configure_logging", capture)
    return stream


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def app(settings: Settings, log_stream: io.StringIO) -> FastAPI:
    return main.create_app(settings)


@asynccontextmanager
async def serve(
    app: FastAPI, client: tuple[str, int] = NETWORK_CLIENT
) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=client)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as http,
    ):
        yield http


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with serve(app) as http:
        yield http


def log_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]
