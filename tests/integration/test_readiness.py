import gc
import io
import socket
import warnings
from pathlib import Path
from unittest.mock import Mock

import docker
import pytest
from app import main
from app.config import Settings
from app.infra.observability.telemetry import Telemetry, configure_telemetry
from fastapi import FastAPI
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import serve
from tests.integration.conftest import DatabaseServer, _require_image

pytestmark = pytest.mark.anyio


@pytest.fixture
def database_settings(settings: Settings, database_server: DatabaseServer) -> Settings:
    return settings.model_copy(
        update={"database_url": type(settings.database_url)(database_server.url("myjcard_app"))}
    )


async def test_ac6_readyz_is_ok_when_the_database_answers(
    database_settings: Settings, log_stream: io.StringIO
) -> None:
    async with serve(main.create_app(database_settings)) as http:
        response = await http.get("/api/v1/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert database_settings.database_url.get_secret_value() not in log_stream.getvalue()


async def test_ac5_database_calls_are_traced_through_sqlalchemy_and_asyncpg(
    database_settings: Settings, monkeypatch: pytest.MonkeyPatch, log_stream: io.StringIO
) -> None:
    monkeypatch.delenv("OTEL_SDK_DISABLED")
    exporter = InMemorySpanExporter()

    def in_memory(app: FastAPI, engine: AsyncEngine, settings: Settings) -> Telemetry | None:
        return configure_telemetry(
            app,
            engine,
            settings,
            span_processor=SimpleSpanProcessor(exporter),
            metric_reader=InMemoryMetricReader(),
        )

    monkeypatch.setattr(main, "configure_telemetry", in_memory)
    enabled = database_settings.model_copy(update={"otel_sdk_disabled": False})

    async with serve(main.create_app(enabled)) as http:
        await http.get("/api/v1/readyz")

    spans = exporter.get_finished_spans()
    server = next(span for span in spans if span.parent is None)
    database = [span for span in spans if span.attributes.get("db.system") == "postgresql"]
    scopes = {span.instrumentation_scope.name for span in database if span.instrumentation_scope}
    assert {
        "opentelemetry.instrumentation.sqlalchemy",
        "opentelemetry.instrumentation.asyncpg",
    } <= scopes
    assert {span.context.trace_id for span in database} == {server.context.trace_id}


def test_ac8_missing_database_image_fails_with_build_instructions() -> None:
    with pytest.raises(pytest.fail.Exception, match="just check` in platform/db"):
        _require_image("myjcard-db:absent-for-test")


def test_ac_wp101_an_unreachable_docker_leaves_no_socket_for_a_later_test(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DOCKER_HOST", f"unix://{tmp_path}/absent.sock")

    with warnings.catch_warnings(record=True) as left_open:
        warnings.simplefilter("always", ResourceWarning)
        with pytest.raises(pytest.fail.Exception, match="Docker is not reachable"):
            _require_image("myjcard-db:any")
        gc.collect()

    assert [str(warning.message) for warning in left_open] == []


def test_ac_wp101_the_image_check_does_not_hide_a_socket_left_by_another_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(docker, "from_env", Mock())
    left = [socket.socket(socket.AF_UNIX)]
    left.append(left)  # type: ignore[arg-type]
    del left

    with warnings.catch_warnings(record=True) as left_open:
        warnings.simplefilter("always", ResourceWarning)
        _require_image("myjcard-db:any")

    assert [warning.category for warning in left_open] == [ResourceWarning]


def test_ac_wp101_the_image_check_closes_its_docker_client(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Mock()
    monkeypatch.setattr(docker, "from_env", lambda: client)

    _require_image("myjcard-db:any")

    client.close.assert_called_once_with()
