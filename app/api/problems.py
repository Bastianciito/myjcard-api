from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from app.api.context import current_request_id
from app.domain.refusals import Refusal, RefusalKind
from app.services.refusing import DatabaseFailure, lock_wait_refusal

PROBLEM_MEDIA_TYPE = "application/problem+json"
MAX_LOGGED_ERRORS = 20
MAX_LOGGED_LOCATION_PARTS = 8
MAX_LOGGED_PART_CHARS = 64
LONG_PART = "[TRUNCATED]"
MAP_OF_SENT_NAMES = "fields"
SENT_NAME = "[NAME]"
NOT_STORED = {"Cache-Control": "no-store"}
SCHEMA_REF = "#/components/schemas/{model}"
STATUS_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    406: "not_acceptable",
    409: "conflict",
    412: "precondition_failed",
    413: "content_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    503: "service_unavailable",
}


REFUSAL_STATUSES = {
    RefusalKind.INVALID: 422,
    RefusalKind.NOT_FOUND: 404,
    RefusalKind.CONFLICT: 409,
    RefusalKind.STALE: 412,
}


logger = structlog.get_logger()


class FieldError(BaseModel):
    loc: list[str | int]
    msg: str
    type: str


class Problem(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: str | None = None
    instance: str | None = None
    code: str
    errors: list[FieldError] | None = None


class ContractError(RuntimeError):
    pass


class ProblemAPI(FastAPI):
    def openapi(self) -> dict[str, Any]:
        schema = super().openapi()
        problem = Problem.model_json_schema(mode="serialization", ref_template=SCHEMA_REF)
        nested = problem.pop("$defs")
        for field in problem["properties"].values():
            if "default" in field and field["default"] is None:
                del field["default"]
        schemas = schema.setdefault("components", {}).setdefault("schemas", {})
        for name, component in {**nested, Problem.__name__: problem}.items():
            if schemas.setdefault(name, component) != component:
                raise ContractError(f"another model is named {name}: rename it")
        return schema


def problem_responses(*statuses: int) -> dict[int | str, dict[str, Any]]:
    reference = {"$ref": SCHEMA_REF.format(model=Problem.__name__)}
    return {status: {"content": {PROBLEM_MEDIA_TYPE: {"schema": reference}}} for status in statuses}


class ProblemError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        detail: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        try:
            HTTPStatus(status)
        except ValueError:
            raise ValueError(f"unknown HTTP status {status}") from None
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail
        self.headers = headers


class ProblemResponse(JSONResponse):
    media_type = PROBLEM_MEDIA_TYPE


def _instance() -> str | None:
    request_id = current_request_id.get()
    return f"urn:uuid:{request_id}" if request_id else None


def problem_response(
    status: int,
    code: str,
    detail: str | None = None,
    errors: Sequence[FieldError] | None = None,
    headers: Mapping[str, str] | None = None,
) -> ProblemResponse:
    problem = Problem(
        title=HTTPStatus(status).phrase,
        status=status,
        detail=detail,
        instance=_instance(),
        code=code,
        errors=list(errors) if errors is not None else None,
    )
    return ProblemResponse(
        problem.model_dump(exclude_none=True),
        status_code=status,
        headers={**NOT_STORED, **(headers or {})},
    )


def code_for_status(status: int) -> str:
    return STATUS_CODES.get(status, "http_error")


def _client_detail(status: int, detail: object) -> str | None:
    if status >= 500 or not isinstance(detail, str) or detail == HTTPStatus(status).phrase:
        return None
    return detail


async def _http_exception(_: Request, error: Exception) -> ProblemResponse:
    if not isinstance(error, HTTPException):
        raise error
    detail = _client_detail(error.status_code, error.detail)
    return problem_response(
        error.status_code, code_for_status(error.status_code), detail, headers=error.headers
    )


def _field_error(detail: Mapping[str, Any]) -> FieldError:
    return FieldError(loc=list(detail["loc"]), msg=str(detail["msg"]), type=str(detail["type"]))


def _logged_location(error: FieldError) -> list[str | int]:
    location = error.loc[:-1] if error.type == "extra_forbidden" else error.loc
    logged: list[str | int] = []
    for before, part in zip([None, *location], location[:MAX_LOGGED_LOCATION_PARTS], strict=False):
        if isinstance(part, str) and before == MAP_OF_SENT_NAMES:
            logged.append(SENT_NAME)
        elif isinstance(part, str) and len(part) > MAX_LOGGED_PART_CHARS:
            logged.append(LONG_PART)
        else:
            logged.append(part)
    return logged


async def _validation_error(_: Request, error: Exception) -> ProblemResponse:
    if not isinstance(error, RequestValidationError):
        raise error
    errors = [_field_error(detail) for detail in error.errors()]
    logger.info(
        "http.validation_failed",
        count=len(errors),
        errors=[
            {"type": item.type, "loc": _logged_location(item)}
            for item in errors[:MAX_LOGGED_ERRORS]
        ],
    )
    return problem_response(422, "validation_error", "The request is not valid.", errors)


async def _problem_error(_: Request, error: Exception) -> ProblemResponse:
    if not isinstance(error, ProblemError):
        raise error
    return problem_response(error.status, error.code, error.detail, headers=error.headers)


async def _refusal(_: Request, error: Exception) -> ProblemResponse:
    if not isinstance(error, Refusal):
        raise error
    errors = [
        FieldError(loc=list(issue.loc), msg=issue.msg, type=issue.type) for issue in error.issues
    ]
    return problem_response(
        REFUSAL_STATUSES[error.kind], error.code, error.detail, errors=errors or None
    )


async def _database_error(_: Request, error: Exception) -> ProblemResponse:
    refusal = lock_wait_refusal(error)
    if refusal is None:
        raise error
    return await _refusal(_, refusal)


def install_problem_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DatabaseFailure, _database_error)
    app.add_exception_handler(Refusal, _refusal)
    app.add_exception_handler(HTTPException, _http_exception)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(ProblemError, _problem_error)
