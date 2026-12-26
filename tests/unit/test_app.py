import io
import threading
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from app.config import Settings, SettingsError
from app.main import build_api, create_app
from app.version import SERVICE_NAME, SERVICE_VERSION
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import log_lines, serve

pytestmark = pytest.mark.anyio


def requests_logged(stream: io.StringIO) -> list[dict[str, Any]]:
    return [line for line in log_lines(stream) if line["event"] == "http.request"]


async def test_ac2_create_app_returns_a_configured_fastapi_app(settings: Settings) -> None:
    app = create_app(settings)

    assert isinstance(app, FastAPI)
    assert app.state.settings is settings
    assert app.title == "myjcard API"
    assert app.version == SERVICE_VERSION


async def test_ac2_create_app_loads_settings_from_the_environment(
    local_environment: Path,
) -> None:
    app = create_app()

    assert app.state.settings.env == "local"


async def test_ac3_create_app_refuses_to_start_without_required_variables(
    isolated_environment: Path,
) -> None:
    with pytest.raises(SettingsError, match="MYJCARD_DATABASE_URL"):
        create_app()


async def test_ac2_docs_and_openapi_are_not_served_without_a_session(
    client: httpx.AsyncClient,
) -> None:
    for path in ("/api/docs", "/api/openapi.json", "/docs", "/openapi.json", "/redoc"):
        assert (await client.get(path)).status_code == 404


async def test_ac2_openapi_schema_is_built_without_settings() -> None:
    schema = build_api().openapi()

    assert schema["info"] == {"title": "myjcard API", "version": SERVICE_VERSION}
    assert {"/api/v1/healthz", "/api/v1/readyz"} <= set(schema["paths"])
    healthz = schema["paths"]["/api/v1/healthz"]["get"]
    assert healthz["summary"] == "Liveness probe"
    assert healthz["description"]


async def test_ac2_service_name_is_the_distribution_name() -> None:
    assert SERVICE_NAME == "myjcard-api"


async def test_ac4_requests_are_logged_with_route_template_and_request_id(
    client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    response = await client.get("/api/v1/healthz", headers={"Authorization": "Bearer leak"})

    [line] = requests_logged(log_stream)
    assert line["request_id"] == response.headers["X-Request-ID"]
    assert line["http"] == {
        "method": "GET",
        "route": "/api/v1/healthz",
        "status": 200,
        "duration_ms": line["http"]["duration_ms"],
    }
    assert isinstance(line["http"]["duration_ms"], int)
    assert "leak" not in log_stream.getvalue()


async def test_ac4_unmatched_paths_are_not_logged_verbatim(
    client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    await client.get("/api/v1/nothing/0193f6c2-aaaa-7bbb-8ccc-1234567890ab?name=private")

    [line] = requests_logged(log_stream)
    assert line["http"]["route"] is None
    assert "private" not in log_stream.getvalue()
    assert "0193f6c2" not in log_stream.getvalue()


async def test_ac4_settings_and_database_url_never_reach_the_logs(
    client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    await client.get("/api/v1/readyz")

    assert "dev_app" not in log_stream.getvalue()
    assert "127.0.0.1:1" not in log_stream.getvalue()


async def test_ac4_startup_and_shutdown_are_logged(
    settings: Settings, log_stream: io.StringIO
) -> None:
    async with serve(create_app(settings)):
        pass

    events = [line["event"] for line in log_lines(log_stream)]
    assert events == ["app.started", "app.stopped"]


async def test_ac7_request_id_is_a_uuid_returned_on_every_response(
    client: httpx.AsyncClient,
) -> None:
    first = (await client.get("/api/v1/healthz")).headers["X-Request-ID"]
    second = (await client.get("/missing")).headers["X-Request-ID"]

    assert UUID(first) != UUID(second)


async def test_ac7_incoming_request_id_is_not_trusted(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/healthz", headers={"X-Request-ID": "forged-value"})

    assert response.headers["X-Request-ID"] != "forged-value"
    UUID(response.headers["X-Request-ID"])


async def test_ac2_lifespan_disposes_the_engine(
    settings: Settings, log_stream: io.StringIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    disposed: list[AsyncEngine] = []
    original = AsyncEngine.dispose

    async def spy(engine: AsyncEngine, *, close: bool = True) -> None:
        disposed.append(engine)
        await original(engine, close=close)

    monkeypatch.setattr(AsyncEngine, "dispose", spy)
    app = create_app(settings)
    async with serve(app) as http:
        await http.get("/api/v1/readyz")
        assert disposed == []

    assert disposed == [app.state.engine]
    assert app.state.telemetry is None


class TelemetrySpy:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls = 0
        self.error = error

    def shutdown(self) -> None:
        self.calls += 1
        if self.error is not None:
            raise self.error


async def test_ac2_failing_dispose_still_shuts_telemetry_down(
    settings: Settings, log_stream: io.StringIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(engine: AsyncEngine, *, close: bool = True) -> None:
        raise OSError("postgresql://u:S3cretPw@h/db")

    monkeypatch.setattr(AsyncEngine, "dispose", broken)
    app = create_app(settings)
    telemetry = TelemetrySpy()
    app.state.telemetry = telemetry

    async with serve(app):
        pass

    assert telemetry.calls == 1
    failures = [line for line in log_lines(log_stream) if line["event"] == "app.shutdown_failed"]
    assert [line["extra"] for line in failures] == [{"step": "engine", "error": "OSError"}]
    assert "S3cretPw" not in log_stream.getvalue()
    assert log_lines(log_stream)[-1]["event"] == "app.stopped"


async def test_ac2_failing_telemetry_shutdown_is_logged_and_does_not_raise(
    settings: Settings, log_stream: io.StringIO
) -> None:
    app = create_app(settings)
    app.state.telemetry = TelemetrySpy(RuntimeError("flush failed"))

    async with serve(app):
        pass

    failures = [line for line in log_lines(log_stream) if line["event"] == "app.shutdown_failed"]
    assert [line["extra"] for line in failures] == [{"step": "telemetry", "error": "RuntimeError"}]


async def test_ac2_telemetry_shutdown_runs_off_the_event_loop(
    settings: Settings, log_stream: io.StringIO
) -> None:
    loop_thread = threading.get_ident()
    seen: list[int] = []

    class Recorder:
        def shutdown(self) -> None:
            seen.append(threading.get_ident())

    app = create_app(settings)
    app.state.telemetry = Recorder()

    async with serve(app):
        pass

    assert len(seen) == 1
    assert seen[0] != loop_thread
