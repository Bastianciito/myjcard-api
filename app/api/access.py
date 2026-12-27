from collections.abc import Sequence
from dataclasses import dataclass

from fastapi import Request

from app.api.context import bind_principal
from app.api.problems import ProblemError
from app.domain.auth.networks import Client, parse_address
from app.domain.auth.scopes import ALL_SCOPES, Scope
from app.domain.auth.sessions import csrf_token, is_csrf_token, is_session_id
from app.domain.principal import Principal
from app.services.auth import AuthService, CurrentUser

SESSION_COOKIE = "__Host-session"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
OTHER_SITES = frozenset({"cross-site", "same-site"})
COOKIE_SPACES = b" \t"


@dataclass(frozen=True, slots=True)
class Access:
    principal: Principal
    user: CurrentUser
    scopes: Sequence[Scope]
    session_id: str | None = None

    @property
    def csrf_token(self) -> str | None:
        return None if self.session_id is None else csrf_token(self.session_id)


def auth_service(request: Request) -> AuthService:
    state = request.app.state
    return AuthService(state.session_factory, state.login_memory, state.clock)


def client_of(request: Request) -> Client:
    host = request.client.host if request.client else None
    return Client(parse_address(host), request.headers.get("user-agent"))


def _session_cookies(request: Request) -> list[bytes]:
    pairs = [
        pair.strip(COOKIE_SPACES).partition(b"=")
        for name, value in request.headers.raw
        if name == b"cookie"
        for pair in value.split(b";")
    ]
    return [value for name, _, value in pairs if name == SESSION_COOKIE.encode()]


def session_cookie(request: Request) -> str | None:
    cookies = _session_cookies(request)
    if len(cookies) != 1:
        return None
    session_id = cookies[0].decode("latin-1")
    return session_id if is_session_id(session_id) else None


def check_origin(request: Request) -> None:
    fetch_sites = request.headers.getlist("sec-fetch-site")
    from_the_site = request.headers.getlist("origin") == [request.app.state.settings.public_origin]
    if not from_the_site or any(site != "same-origin" for site in fetch_sites):
        raise ProblemError(403, "origin_rejected", "The request does not come from the site.")


def _check_reading_site(request: Request) -> None:
    if not OTHER_SITES.isdisjoint(request.headers.getlist("sec-fetch-site")):
        raise ProblemError(403, "origin_rejected", "The request does not come from the site.")


def _check_csrf_token(request: Request, session_id: str) -> None:
    tokens = request.headers.getlist(CSRF_HEADER)
    if len(tokens) != 1 or not is_csrf_token(session_id, tokens[0].encode("latin-1")):
        raise ProblemError(403, "csrf_invalid", "The CSRF token is missing or not valid.")


def _has_bearer_token(request: Request) -> bool:
    credentials = request.headers.getlist("authorization")
    return any(value.partition(" ")[0].lower() == "bearer" for value in credentials)


async def authenticate(request: Request) -> Access:
    has_token = _has_bearer_token(request)
    if has_token and _session_cookies(request):
        raise ProblemError(
            400, "ambiguous_credentials", "Send the session cookie or a token, not both."
        )
    if request.method in SAFE_METHODS and not has_token and _session_cookies(request):
        _check_reading_site(request)
    session_id = None if has_token else session_cookie(request)
    user = None if session_id is None else await auth_service(request).current_user(session_id)
    if session_id is None or user is None:
        raise ProblemError(401, "unauthorized", "Sign in to continue.")
    principal = Principal(user.id)
    bind_principal(principal)
    if request.method not in SAFE_METHODS:
        check_origin(request)
        _check_csrf_token(request, session_id)
    return Access(principal, user, ALL_SCOPES, session_id)
