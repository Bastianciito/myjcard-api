from typing import Literal, TypedDict
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, SecretStr, field_validator

from app.api.access import SESSION_COOKIE, Access, auth_service, client_of, session_cookie
from app.api.context import bind_principal
from app.api.problems import NOT_STORED, ProblemError, problem_responses
from app.api.routes import LoginRoute, SecuredRoute
from app.api.v1.dependencies import CallerAccess, WebAccess
from app.domain.auth.login_guard import LoginRefused
from app.domain.auth.scopes import ALL_SCOPES, Scope
from app.domain.auth.sessions import SESSION_LIFETIME
from app.domain.auth.usernames import MAX_USERNAME_CHARS
from app.domain.principal import Principal


class CookieAttributes(TypedDict):
    path: str
    secure: bool
    httponly: bool
    samesite: Literal["lax"]


SESSION_COOKIE_ATTRIBUTES: CookieAttributes = {
    "path": "/",
    "secure": True,
    "httponly": True,
    "samesite": "lax",
}

router = APIRouter(prefix="/auth", tags=["auth"], route_class=SecuredRoute)
login_router = APIRouter(prefix="/auth", tags=["auth"], route_class=LoginRoute)


class LoginRequest(BaseModel):
    username: str = Field(max_length=MAX_USERNAME_CHARS)
    password: SecretStr

    @field_validator("password")
    @classmethod
    def _password_is_text(cls, value: SecretStr) -> SecretStr:
        if any("\ud800" <= character <= "\udfff" for character in value.get_secret_value()):
            raise ValueError("must be valid text")
        return value


class User(BaseModel):
    id: UUID
    username: str
    timezone: str
    day_start_hour: int


class CurrentAccess(BaseModel):
    user: User
    scopes: list[Scope]
    csrf_token: str | None


def _describe(access: Access) -> CurrentAccess:
    user = access.user
    return CurrentAccess(
        user=User(
            id=user.id,
            username=user.username,
            timezone=user.timezone,
            day_start_hour=user.day_start_hour,
        ),
        scopes=list(access.scopes),
        csrf_token=access.csrf_token,
    )


@login_router.post(
    "/login",
    summary="Open a web session",
    description=(
        "Sets the `__Host-session` cookie. Needs the `Origin` of the site, but no CSRF token. "
        "Errors: 401 `invalid_credentials`, 403 `origin_rejected`, 409 `conflict`, "
        "413 `content_too_large`, "
        "422 `validation_error`, 429 `rate_limited` with `Retry-After`."
    ),
    responses=problem_responses(401, 403, 409, 413, 422, 429),
)
async def login(credentials: LoginRequest, request: Request, response: Response) -> CurrentAccess:
    try:
        opened = await auth_service(request).login(
            credentials.username,
            credentials.password.get_secret_value(),
            client_of(request),
            session_cookie(request),
        )
    except LoginRefused as refused:
        raise ProblemError(
            429,
            "rate_limited",
            "Too many attempts. Wait before you try again.",
            {"Retry-After": str(refused.retry_after)},
        ) from None
    if opened is None:
        raise ProblemError(401, "invalid_credentials", "The username or password is not correct.")
    access = Access(Principal(opened.user.id), opened.user, ALL_SCOPES, opened.session_id)
    bind_principal(access.principal)
    response.headers.update(NOT_STORED)
    response.set_cookie(
        SESSION_COOKIE,
        opened.session_id,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        **SESSION_COOKIE_ATTRIBUTES,
    )
    return _describe(access)


@router.post(
    "/logout",
    status_code=204,
    summary="Close the web session",
    description=(
        "Deletes the session and its cookie. Needs the `Origin` of the site and `X-CSRF-Token`. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `origin_rejected`, "
        "`csrf_invalid` or, with a personal token, `insufficient_scope`, 409 `conflict`."
    ),
    responses=problem_responses(400, 401, 403, 409),
)
async def logout(access: WebAccess, request: Request, response: Response) -> None:
    if access.session_id is not None:
        await auth_service(request).logout(access.session_id)
    response.headers.update(NOT_STORED)
    response.delete_cookie(SESSION_COOKIE, **SESSION_COOKIE_ATTRIBUTES)


@router.get(
    "/me",
    summary="Current user, scopes and CSRF token",
    description=(
        "`csrf_token` is null with a personal token. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `origin_rejected`."
    ),
    responses=problem_responses(400, 401, 403),
)
async def me(access: CallerAccess, response: Response) -> CurrentAccess:
    response.headers.update(NOT_STORED)
    return _describe(access)
