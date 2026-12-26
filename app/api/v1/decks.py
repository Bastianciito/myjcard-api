from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import AfterValidator, BaseModel, Field

from app.api.access import Access
from app.api.routes import SecuredRoute
from app.api.v1.common import (
    DEFAULT_PAGE,
    Cursor,
    IfMatch,
    RequestModel,
    absent,
    after_of,
    etag,
    page_of,
    precondition,
    resource_responses,
)
from app.api.v1.dependencies import require_scope
from app.api.v1.params import EntityId, PageLimit
from app.domain.auth.scopes import Scope
from app.domain.refusals import invalid
from app.domain.text_rules import clean_deck_name, split_deck_path
from app.services.decks import Deck, DeckChanges, DeckService, StudyClock

router = APIRouter(prefix="/decks", tags=["decks"], route_class=SecuredRoute)

Reader = Annotated[Access, require_scope(Scope.DECKS_READ)]
Writer = Annotated[Access, require_scope(Scope.DECKS_WRITE)]
DeckName = Annotated[
    str,
    AfterValidator(clean_deck_name),
    Field(description="1 to 100 characters, without '::' and not starting or ending with ':'."),
]


class DeckCreate(RequestModel):
    name: DeckName
    parent_id: UUID | None = absent("Null or absent makes a first-level deck.")
    preset_id: UUID | None = absent("Absent takes the preset of the parent, or the default one.")


class DeckUpdate(RequestModel):
    name: DeckName = absent()
    parent_id: UUID | None = absent("Null moves the deck to the first level.")
    preset_id: UUID = absent()


class DeckDetail(BaseModel):
    id: UUID
    name: str
    parent_id: UUID | None
    preset_id: UUID
    version: int
    created_at: datetime


class DeckList(BaseModel):
    items: list[DeckDetail]
    next_cursor: str | None


class DeckStats(BaseModel):
    new: int
    learning: int
    review: int


class DeckStatsItem(DeckStats):
    deck_id: UUID


class DeckStatsList(BaseModel):
    items: list[DeckStatsItem]


def _service(request: Request) -> DeckService:
    return DeckService(request.app.state.session_factory, request.app.state.clock)


def _detail(deck: Deck) -> DeckDetail:
    return DeckDetail.model_validate(deck, from_attributes=True)


def _path(name: str) -> tuple[str, ...]:
    try:
        return split_deck_path(name)
    except ValueError as error:
        raise invalid("invalid_deck_name", f"No deck can have this name: it {error}.") from None


@router.get(
    "",
    summary="List decks or find one by its full name",
    description=(
        "`name` is a full name such as `A::B`, without looking at case; with it the answer has "
        "the deck or no item. Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, "
        "403 `insufficient_scope` or `origin_rejected`, 422 `validation_error`, `invalid_cursor` "
        "or "
        "`invalid_deck_name`."
    ),
    responses=resource_responses(400, 401, 403, 422),
)
async def list_decks(
    access: Reader,
    request: Request,
    name: Annotated[str | None, Query(description="Full name of a deck.")] = None,
    cursor: Cursor = None,
    limit: PageLimit = DEFAULT_PAGE,
) -> DeckList:
    if name is not None:
        found = await _service(request).named(access.user.id, _path(name))
        return DeckList(items=[] if found is None else [_detail(found)], next_cursor=None)
    page = await _service(request).page(access.user.id, after_of(cursor), limit + 1)
    items, next_cursor = page_of(page, limit)
    return DeckList(items=[_detail(item) for item in items], next_cursor=next_cursor)


@router.post(
    "",
    status_code=201,
    summary="Create a deck",
    description=(
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
        "`origin_rejected` or `csrf_invalid`, 404 `deck_not_found` or `preset_not_found`, "
        "409 `deck_name_taken` or `conflict`, 413 `content_too_large`, 422 `validation_error`, "
        "`deck_too_deep` or `deck_limit_reached`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 413, 422, etag_on=201),
)
async def create_deck(
    deck: DeckCreate, access: Writer, request: Request, response: Response
) -> DeckDetail:
    created = await _service(request).create(
        access.user.id, deck.name, deck.parent_id, deck.preset_id
    )
    response.headers["ETag"] = etag(created.version)
    return _detail(created)


@router.get(
    "/stats",
    summary="Cards of every deck that wait today",
    description=(
        "All the decks in one answer, without pages, each with the numbers of "
        "`/decks/{deck_id}/stats`. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope` or "
        "`origin_rejected`."
    ),
    responses=resource_responses(400, 401, 403),
)
async def list_deck_stats(access: Reader, request: Request) -> DeckStatsList:
    study = StudyClock(access.user.timezone, access.user.day_start_hour)
    counted = await _service(request).all_counts(access.user.id, study)
    return DeckStatsList(
        items=[
            DeckStatsItem(
                deck_id=deck_id, new=counts.new, learning=counts.learning, review=counts.review
            )
            for deck_id, counts in counted
        ]
    )


@router.get(
    "/{deck_id}",
    summary="One deck",
    description=(
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope` or "
        "`origin_rejected`, "
        "404 `deck_not_found`, 422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 422, etag_on=200),
)
async def get_deck(
    deck_id: EntityId, access: Reader, request: Request, response: Response
) -> DeckDetail:
    deck = await _service(request).get(access.user.id, deck_id)
    response.headers["ETag"] = etag(deck.version)
    return _detail(deck)


@router.get(
    "/{deck_id}/stats",
    summary="Cards of a deck and its subdecks that wait today",
    description=(
        "`new` and `review` respect the daily limits of the deck, its subdecks and its parents; "
        "`learning` counts also the cards due in the next 20 minutes. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope` or "
        "`origin_rejected`, "
        "404 `deck_not_found`, 422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 422),
)
async def get_deck_stats(deck_id: EntityId, access: Reader, request: Request) -> DeckStats:
    study = StudyClock(access.user.timezone, access.user.day_start_hour)
    counts = await _service(request).counts(access.user.id, deck_id, study)
    return DeckStats(new=counts.new, learning=counts.learning, review=counts.review)


@router.patch(
    "/{deck_id}",
    summary="Rename or move a deck, or change its preset",
    description=(
        "Only what is sent changes; a move takes the subdecks along. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
        "`origin_rejected` or `csrf_invalid`, 404 `deck_not_found` or `preset_not_found`, "
        "409 `deck_name_taken` or `conflict`, 412 `precondition_failed`, "
        "413 `content_too_large`, 422 `validation_error`, `deck_cycle` or `deck_too_deep`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 412, 413, 422, etag_on=200),
)
async def change_deck(  # noqa: PLR0913, PLR0917
    deck_id: EntityId,
    deck: DeckUpdate,
    if_match: IfMatch,
    access: Writer,
    request: Request,
    response: Response,
) -> DeckDetail:
    changed = await _service(request).change(
        access.user.id,
        deck_id,
        precondition(if_match),
        DeckChanges(
            name=deck.name,
            moves="parent_id" in deck.model_fields_set,
            parent_id=deck.parent_id,
            preset_id=deck.preset_id,
        ),
    )
    response.headers["ETag"] = etag(changed.version)
    return _detail(changed)


@router.delete(
    "/{deck_id}",
    status_code=204,
    summary="Delete a deck and its subdecks",
    description=(
        "Only when none of them has cards. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
        "`origin_rejected` or `csrf_invalid`, 404 `deck_not_found`, "
        "409 `deck_not_empty` or `conflict`, "
        "422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 422),
)
async def delete_deck(deck_id: EntityId, access: Writer, request: Request) -> None:
    await _service(request).delete(access.user.id, deck_id)
