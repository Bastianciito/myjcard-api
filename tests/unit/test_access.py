import io
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

import httpx
import pytest
from app.api.access import Access
from app.api.routes import LimitedRoute, LoginRoute, SecuredRoute
from app.api.v1 import auth
from app.api.v1.dependencies import (
    CallerAccess,
    RequireScope,
    get_access,
    require_scope,
    require_web_session,
)
from app.api.v1.router import router as v1_router
from app.domain.auth.scopes import ALL_SCOPES, Scope
from app.domain.principal import Principal
from app.services.auth import CurrentUser
from fastapi import APIRouter, FastAPI, Request
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel

from tests.conftest import LOCAL_ENVIRONMENT, log_lines

ORIGIN = LOCAL_ENVIRONMENT["MYJCARD_PUBLIC_ORIGIN"]
LOGIN = "/api/v1/auth/login"
PUBLIC = {"/api/v1/healthz", "/api/v1/readyz", LOGIN}
ANY_SCOPE = {"/api/v1/auth/me"}
USER = CurrentUser(UUID(int=1), "me", "UTC", 4)


class Text(BaseModel):
    text: str


class OpenRoute(LimitedRoute):
    async def admit(self, request: Request) -> None: ...


def access(scopes: tuple[Scope, ...] = ALL_SCOPES, session_id: str | None = "id") -> Access:
    return Access(Principal(USER.id), USER, scopes, session_id)


def calls(dependant: Dependant) -> set[object]:
    found: set[object] = {dependant.call}
    for dependency in dependant.dependencies:
        found |= calls(dependency)
    return found


def unprotected(router: APIRouter) -> set[str]:
    found = set()
    for context in iter_route_contexts(router.routes):
        route = context.original_route
        if not isinstance(route, APIRoute):
            continue
        used = calls(route.dependant)
        authorized = require_web_session in used or any(
            isinstance(call, RequireScope) for call in used
        )
        path = context.path_format
        allowed = authorized or (path in ANY_SCOPE and get_access in used)
        if path not in PUBLIC and not (isinstance(route, SecuredRoute) and allowed):
            found.add(str(path))
    return found


def test_ac_wp008_every_route_checks_who_calls_it_and_its_scope() -> None:
    assert unprotected(v1_router) == set()


def test_ac_wp008_the_check_sees_a_route_without_protection() -> None:
    router = APIRouter()
    secured = APIRouter(route_class=SecuredRoute)

    @router.get("/open")
    async def open_route(caller: Annotated[Access, require_scope(Scope.DECKS_READ)]) -> None: ...

    @secured.get("/no-scope")
    async def no_scope(caller: CallerAccess) -> None: ...

    @secured.get("/good")
    async def good(caller: Annotated[Access, require_scope(Scope.DECKS_READ)]) -> None: ...

    router.include_router(secured)

    assert unprotected(router) == {"/open", "/no-scope"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ([], (401, "unauthorized")),
        ([("Authorization", "Bearer mjc_pat_a_b")], (401, "unauthorized")),
        ([("Authorization", "Basic YTpi")], (401, "unauthorized")),
        ([("Cookie", "__Host-session=short")], (401, "unauthorized")),
        (
            [("Authorization", "bearer x"), ("Cookie", f"__Host-session={'a' * 43}")],
            (400, "ambiguous_credentials"),
        ),
    ],
)
@pytest.mark.parametrize(("method", "path"), [("GET", "me"), ("POST", "logout")])
async def test_ac_wp008_a_request_without_a_good_credential_is_refused(
    client: httpx.AsyncClient,
    headers: list[tuple[str, str]],
    expected: tuple[int, str],
    method: str,
    path: str,
) -> None:
    response = await client.request(method, f"/api/v1/auth/{path}", headers=headers)

    assert (response.status_code, response.json()["code"]) == expected
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_ac_wp008_a_route_needs_the_scope_of_its_token(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    granted: dict[str, Access] = {}

    class GrantedRoute(LimitedRoute):
        async def admit(self, request: Request) -> None:
            request.state.access = granted["access"]

    router = APIRouter(route_class=GrantedRoute)

    @router.get("/decks")
    async def decks(caller: Annotated[Access, require_scope(Scope.DECKS_READ)]) -> str:
        return str(caller.principal)

    router.add_api_route("/logout", auth.logout, methods=["POST"], status_code=204)
    router.add_api_route("/me", auth.me, methods=["GET"])
    app.include_router(router)

    granted["access"] = access((Scope.DECKS_READ,), session_id=None)
    assert (await client.get("/decks")).status_code == 200
    me = (await client.get("/me")).json()
    assert (me["scopes"], me["csrf_token"]) == (["decks:read"], None)
    refused = await client.post("/logout")
    assert (refused.status_code, refused.json()["code"]) == (403, "insufficient_scope")
    granted["access"] = access((Scope.NOTES_READ,), session_id=None)
    refused = await client.get("/decks")
    assert (refused.status_code, refused.json()["code"]) == (403, "insufficient_scope")


@pytest.mark.anyio
async def test_ac_wp008_a_scope_on_a_route_that_checks_nobody_fails_closed(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    @app.get("/decks")
    async def decks(caller: Annotated[Access, require_scope(Scope.DECKS_READ)]) -> None: ...

    assert (await client.get("/decks")).status_code == 500


@pytest.mark.anyio
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "https://evil.example"},
        {"Origin": f"{ORIGIN}.evil.example"},
        {"Origin": "null"},
        {"Origin": ORIGIN, "Sec-Fetch-Site": "same-site"},
        {"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"},
    ],
)
async def test_ac_wp008_a_login_from_another_site_is_refused_before_its_body_is_read(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.post(LOGIN, content=b"x" * 5000, headers=headers)

    assert (response.status_code, response.json()["code"]) == (403, "origin_rejected")


BAD_BODIES: dict[str, tuple[bytes, str | None]] = {
    "text": (b'{"username": "me", "password": "x"}', "text/plain"),
    "form": (b"username=me&password=x", "application/x-www-form-urlencoded"),
    "no type": (b'{"username": "me", "password": "x"}', None),
    "broken": (b'{"username"', "application/json"),
    "not utf-8": (b'{"username": "\xff"}', "application/json"),
    "deep": (b"[" * 4000, "application/json"),
    "long number": (b"1" * 4090, "application/json"),
    "surrogate": (b'{"username": "\\ud800", "password": "x"}', "application/json"),
    "surrogate password": (b'{"username": "me", "password": "\\ud800"}', "application/json"),
    "long name": (b'{"username": "%s", "password": "x"}' % (b"a" * 65), "application/json"),
    "no password": (b'{"username": "me"}', "application/json"),
    "empty": (b"", "application/json"),
}


@pytest.mark.anyio
@pytest.mark.parametrize("name", list(BAD_BODIES))
async def test_ac_wp008_a_login_that_is_not_good_json_gives_422(
    client: httpx.AsyncClient, name: str
) -> None:
    body, content_type = BAD_BODIES[name]
    headers = {"Origin": ORIGIN} | ({"Content-Type": content_type} if content_type else {})

    response = await client.post(LOGIN, content=body, headers=headers)

    assert (response.status_code, response.json()["code"]) == (422, "validation_error")


@pytest.mark.anyio
async def test_ac_wp008_a_password_in_a_bad_login_reaches_no_log_or_answer(
    client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    body = {"username": {"nested": "BodyLeak1"}, "password": ["BodyLeak2"]}

    response = await client.post(LOGIN, json=body, headers={"Origin": ORIGIN})

    assert response.status_code == 422
    assert "BodyLeak" not in response.text + log_stream.getvalue()


async def pieces(sent: list[int], size: int, count: int) -> AsyncIterator[bytes]:
    for _ in range(count):
        sent.append(size)
        yield b" " * size


@pytest.mark.anyio
@pytest.mark.parametrize("length", [None, "10", "999999999"])
@pytest.mark.parametrize(("route", "limit"), [(LoginRoute, 4 * 1024), (OpenRoute, 1024 * 1024)])
async def test_ac_wp008_a_long_body_is_cut_while_it_is_read(
    app: FastAPI,
    client: httpx.AsyncClient,
    route: type[LimitedRoute],
    limit: int,
    length: str | None,
) -> None:
    router = APIRouter(route_class=route)

    @router.post("/text")
    async def text(body: Text) -> None: ...

    app.include_router(router)
    headers = {"Origin": ORIGIN} | ({"Content-Length": length} if length else {})
    sent: list[int] = []

    response = await client.post("/text", content=pieces(sent, 1024, 5000), headers=headers)

    assert (response.status_code, response.json()["code"]) == (413, "content_too_large")
    assert response.headers["content-type"] == "application/problem+json"
    assert sum(sent) == limit + 1024


@pytest.mark.anyio
@pytest.mark.parametrize(("extra", "status"), [(0, 200), (1, 413)])
async def test_ac_wp008_the_limit_is_one_megabyte_to_the_byte(
    app: FastAPI, client: httpx.AsyncClient, extra: int, status: int
) -> None:
    router = APIRouter(route_class=OpenRoute)

    @router.post("/text")
    async def text(body: Text) -> None: ...

    app.include_router(router)
    body = b'{"text":""}'.ljust(1024 * 1024 + extra)

    response = await client.post(
        "/text", content=body, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == status


@pytest.mark.anyio
async def test_ac_wp008_the_credential_is_checked_before_the_body_is_read(
    app: FastAPI, client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    router = APIRouter(route_class=SecuredRoute)

    @router.post("/text")
    async def text(body: Text, caller: CallerAccess) -> None: ...

    app.include_router(router)
    sent: list[int] = []

    response = await client.post("/text", content=pieces(sent, 1024, 10))

    assert response.status_code == 401
    assert sent == []
    [line] = [line for line in log_lines(log_stream) if line["event"] == "http.request"]
    assert line["http"]["status"] == 401
