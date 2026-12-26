import re
from base64 import urlsafe_b64decode, urlsafe_b64encode
from typing import Annotated, Any
from uuid import UUID

from fastapi import Header, Query
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.api.problems import ProblemError, problem_responses
from app.domain.refusals import Precondition
from app.domain.text_rules import clean_name

DEFAULT_PAGE = 50
CURSOR = re.compile(r"[A-Za-z0-9_-]{22}")
COMPRESSED_ETAG = re.compile(r'("[0-9]+)-(?:gzip|zstd)"')
ETAG_HEADER = {
    "ETag": {
        "description": "The quoted `version`, to send back in `If-Match`.",
        "required": True,
        "schema": {"type": "string"},
    }
}

Name = Annotated[
    str,
    AfterValidator(clean_name),
    Field(description="1 to 100 characters, saved in NFC without outer spaces."),
]
Cursor = Annotated[str | None, Query(description="The `next_cursor` of the page before.")]
IfMatch = Annotated[
    str,
    Header(
        alias="If-Match",
        description=(
            "The `ETag` of the resource, the quoted `version`, also with the `-gzip` or `-zstd` "
            "that compression adds; or `*`."
        ),
    ),
]


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _without_null_default(schema: dict[str, Any]) -> None:
    schema.pop("default", None)


def absent(description: str | None = None) -> Any:
    return Field(default=None, description=description, json_schema_extra=_without_null_default)


def _uncompressed(tag: str) -> str:
    compressed = COMPRESSED_ETAG.fullmatch(tag)
    return tag if compressed is None else f'{compressed[1]}"'


def precondition(if_match: str) -> Precondition:
    tags = (tag.strip(" \t") for tag in if_match.split(","))
    versions = frozenset(_uncompressed(tag) for tag in tags)
    return Precondition(None if versions == {"*"} else versions)


def etag(version: int) -> str:
    return f'"{version}"'


def after_of(cursor: str | None) -> UUID | None:
    if cursor is None:
        return None
    if CURSOR.fullmatch(cursor) is None:
        raise ProblemError(422, "invalid_cursor", "The cursor is not valid.")
    return UUID(bytes=urlsafe_b64decode(f"{cursor}=="))


def cursor_of(identifier: UUID) -> str:
    return urlsafe_b64encode(identifier.bytes).decode().rstrip("=")


def page_of[Item: Any](found: list[Item], limit: int) -> tuple[list[Item], str | None]:
    items = found[:limit]
    return items, cursor_of(items[-1].id) if len(found) > limit else None


def resource_responses(*errors: int, etag_on: int | None = None) -> dict[int | str, dict[str, Any]]:
    responses = problem_responses(*errors)
    if etag_on is not None:
        responses[etag_on] = {"headers": ETAG_HEADER}
    return responses
