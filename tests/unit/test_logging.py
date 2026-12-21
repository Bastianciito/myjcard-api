import io
import json
import logging
import re
from typing import Any

import pytest
import structlog
from app.infra.observability.logging import LogConfig, bind_request, configure_logging

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def configure(level: str = "info") -> io.StringIO:
    stream = io.StringIO()
    configure_logging(
        LogConfig(service="myjcard-api", version="1.4.2", env="prod", level=level),
        stream=stream,
    )
    return stream


def lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_ac4_log_lines_are_json_with_the_fields_of_the_spec() -> None:
    stream = configure()

    with bind_request(request_id="01JF0000000000000000000000"):
        structlog.get_logger().info(
            "review.recorded",
            http={"method": "POST", "route": "/api/v1/study/reviews", "status": 200},
            rating=3,
        )

    [line] = lines(stream)
    assert list(line) == [
        "ts",
        "level",
        "service",
        "version",
        "env",
        "event",
        "request_id",
        "http",
        "extra",
    ]
    assert TIMESTAMP.match(line["ts"])
    assert line["level"] == "info"
    assert line["service"] == "myjcard-api"
    assert line["version"] == "1.4.2"
    assert line["env"] == "prod"
    assert line["event"] == "review.recorded"
    assert line["request_id"] == "01JF0000000000000000000000"
    assert line["http"]["route"] == "/api/v1/study/reviews"
    assert line["extra"] == {"rating": 3}


def test_ac4_request_context_is_cleared_after_the_request() -> None:
    stream = configure()

    with bind_request(request_id="req-1"):
        pass
    structlog.get_logger().info("app.idle")

    [line] = lines(stream)
    assert "request_id" not in line


@pytest.mark.parametrize(
    "key",
    [
        "authorization",
        "Authorization",
        "cookie",
        "set-cookie",
        "password",
        "new_password",
        "token",
        "access_token",
        "csrf_token",
        "client_secret",
        "api_key",
        "fields",
        "note_fields",
    ],
)
def test_ac4_sensitive_keys_are_removed(key: str) -> None:
    stream = configure()

    structlog.get_logger().info("auth.attempted", **{key: "leak-me"})

    [line] = lines(stream)
    assert "leak-me" not in json.dumps(line)


def test_ac4_sensitive_keys_are_removed_inside_nested_values() -> None:
    stream = configure()

    structlog.get_logger().info(
        "http.request",
        http={"headers": {"Authorization": "Bearer abc", "Cookie": "__Host-session=x"}},
        note={"id": "n1", "fields": {"Anverso": "secret card text"}},
        items=[{"password": "hunter2"}],
    )

    text = json.dumps(lines(stream))
    for leaked in ("Bearer abc", "__Host-session=x", "secret card text", "hunter2"):
        assert leaked not in text
    assert '"id": "n1"' in text


def test_ac4_token_and_credential_patterns_are_scrubbed_from_values() -> None:
    stream = configure()

    structlog.get_logger().info(
        "client.called",
        header="Bearer eyJhbGciOi.payload.sig",
        pat="mjc_pat_7Hq2abcdefghijkl",
        dsn="postgresql+asyncpg://myjcard_app:dev_app@127.0.0.1:5432/myjcard",
    )

    text = json.dumps(lines(stream))
    for leaked in ("eyJhbGciOi", "mjc_pat_7Hq2abcdefghijkl", "dev_app"):
        assert leaked not in text
    assert "myjcard_app" in text


def test_ac4_stdlib_loggers_go_through_the_structlog_bridge() -> None:
    stream = configure()

    logging.getLogger("uvicorn.error").info("Started server process [%d]", 42)
    logging.getLogger("sqlalchemy.pool").warning("conn %s", "postgresql://u:pw123@h/db")

    first, second = lines(stream)
    assert first["event"] == "uvicorn.error.log"
    assert first["extra"] == {"logger": "uvicorn.error", "message": "Started server process [42]"}
    assert first["service"] == "myjcard-api"
    assert TIMESTAMP.match(first["ts"])
    assert second["level"] == "warning"
    assert "pw123" not in json.dumps(second)


def test_ac4_uvicorn_access_log_and_sqlalchemy_statements_are_silenced() -> None:
    stream = configure(level="debug")

    logging.getLogger("uvicorn.access").info('127.0.0.1 - "GET /api/v1/notes?q=x HTTP/1.1" 200')
    logging.getLogger("sqlalchemy.engine.Engine").info("INSERT INTO app.notes VALUES ($1)")

    assert stream.getvalue() == ""


def test_ac4_level_comes_from_the_configuration() -> None:
    stream = configure(level="warning")

    structlog.get_logger().info("app.quiet")
    structlog.get_logger().warning("app.loud")

    assert [line["event"] for line in lines(stream)] == ["app.loud"]


def test_ac4_exceptions_are_rendered_and_scrubbed() -> None:
    stream = configure()

    try:
        raise RuntimeError("cannot reach postgresql://u:topsecret@h/db")
    except RuntimeError:
        structlog.get_logger().exception("db.failed")

    [line] = lines(stream)
    assert "RuntimeError" in line["exception"]
    assert "topsecret" not in json.dumps(line)


def test_ac4_principal_is_bound_when_known() -> None:
    stream = configure()

    with bind_request(request_id="req-2", principal="user:0193"):
        structlog.get_logger().info("auth.checked")

    [line] = lines(stream)
    assert line["principal"] == "user:0193"
