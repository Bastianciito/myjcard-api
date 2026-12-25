import ast
import io
from pathlib import Path

import httpx
import pytest
from app.infra.observability.redaction import redact
from fastapi import APIRouter, FastAPI

APP = Path(__file__).resolve().parents[2] / "app"
LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical", "log", "bind"}
HEADER_NAMES = {"headers", "raw_headers", "cookies", "scope"}
REQUEST_NAMES = {"request"}
SAFE_REQUEST_PARTS = {"request.method", "scope['method']"}
REQUEST_HEADERS = {
    "Authorization": "Bearer HeaderLeak1",
    "Cookie": "__Host-session=HeaderLeak2",
    "X-CSRF-Token": "HeaderLeak3",
    "X-Custom": "HeaderLeak4",
}


def names_headers(node: ast.AST) -> bool:
    if isinstance(node, ast.expr) and ast.unparse(node) in SAFE_REQUEST_PARTS:
        return False
    named = (
        (isinstance(node, ast.Attribute) and node.attr in HEADER_NAMES)
        or (isinstance(node, ast.Name) and node.id in HEADER_NAMES | REQUEST_NAMES)
        or (isinstance(node, ast.Constant) and node.value in HEADER_NAMES)
    )
    return named or any(names_headers(child) for child in ast.iter_child_nodes(node))


def header_log_calls(source: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in LOG_METHODS
        and any(
            names_headers(argument)
            for argument in (*node.args, *(keyword.value for keyword in node.keywords))
        )
    ]


def test_ac_wp008_no_log_call_of_the_app_receives_raw_headers() -> None:
    found = {
        str(path.relative_to(APP)): lines
        for path in APP.rglob("*.py")
        if (lines := header_log_calls(path.read_text()))
    }

    assert found == {}


@pytest.mark.parametrize(
    "argument",
    [
        "request.headers",
        "h=request.headers.raw",
        "h=scope['headers']",
        "h=dict(scope.get('headers', []))",
        "h=headers",
        "s=scope",
        "r=request",
        "s=request.scope",
        "c=request.cookies",
        "s=str(request)",
        "s=dict(scope)",
        "f'{scope}'",
        "s=f'{request.scope}'",
        "s=describe(request.cookies)",
    ],
)
def test_ac_wp008_the_check_sees_a_planted_call(argument: str) -> None:
    assert header_log_calls(f"logger.info('http.seen', {argument})") == [1]
    assert header_log_calls(f"logger.bind({argument}).info('http.seen')") == [1]


def test_ac_wp008_the_check_allows_the_method_of_a_request() -> None:
    source = "logger.info('http.seen', a=request.method, b=scope['method'])"

    assert header_log_calls(source) == []


@pytest.mark.anyio
async def test_ac_wp008_request_headers_never_reach_the_log(
    app: FastAPI, client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    router = APIRouter()

    @router.get("/broken/{number}")
    async def broken(number: int) -> None:
        raise RuntimeError("broken")

    app.include_router(router)

    for path in ("/broken/1", "/broken/text", "/nowhere", "/api/v1/readyz"):
        await client.get(path, headers=REQUEST_HEADERS)

    assert "http.unhandled_exception" in log_stream.getvalue()
    assert "HeaderLeak" not in log_stream.getvalue()


def test_ac_wp008_the_place_of_a_validation_error_is_not_a_header() -> None:
    logged = {"loc": ["cookie", "__Host-session"], "header": ["cookie", "HeaderLeak1"]}

    assert redact(logged) == {
        "loc": ["cookie", "__Host-session"],
        "header": ["cookie", "[REDACTED]"],
    }


def test_ac_wp008_a_name_and_value_pair_with_a_sensitive_name_is_masked() -> None:
    raw = [(b"cookie", b"a=HeaderLeak1"), ("X-CSRF-Token", "HeaderLeak2"), (b"accept", b"*/*")]

    assert redact(raw) == [
        ["cookie", "[REDACTED]"],
        ["X-CSRF-Token", "[REDACTED]"],
        ["accept", "*/*"],
    ]
