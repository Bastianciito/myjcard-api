from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field, SecretStr

from app.api.problems import problem_responses
from app.domain.auth.scopes import Scope

MAX_USERNAME_CHARS = 64

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(max_length=MAX_USERNAME_CHARS)
    password: SecretStr


class User(BaseModel):
    id: UUID
    username: str
    timezone: str
    day_start_hour: int


class CurrentAccess(BaseModel):
    user: User
    scopes: list[Scope]
    csrf_token: str | None


@router.post(
    "/login",
    summary="Open a web session",
    description=(
        "Sets the `__Host-session` cookie. Needs the `Origin` of the site, but no CSRF token. "
        "Errors: 401 `invalid_credentials`, 403 `origin_rejected`, 413 `content_too_large`, "
        "422 `validation_error`, 429 `rate_limited` with `Retry-After`."
    ),
    responses=problem_responses(401, 403, 413, 422, 429),
)
async def login(credentials: LoginRequest) -> CurrentAccess:
    raise NotImplementedError


@router.post(
    "/logout",
    status_code=204,
    summary="Close the web session",
    description=(
        "Deletes the session and its cookie. Needs the `Origin` of the site and `X-CSRF-Token`. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `origin_rejected`, "
        "`csrf_invalid` or, with a personal token, `insufficient_scope`."
    ),
    responses=problem_responses(400, 401, 403),
)
async def logout() -> None:
    raise NotImplementedError


@router.get(
    "/me",
    summary="Current user, scopes and CSRF token",
    description=(
        "`csrf_token` is null with a personal token. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`."
    ),
    responses=problem_responses(400, 401),
)
async def me() -> CurrentAccess:
    raise NotImplementedError
