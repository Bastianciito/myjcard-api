from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, Field, StrictBool

from app.api.access import Access
from app.api.routes import SecuredRoute
from app.api.v1.common import (
    DEFAULT_PAGE,
    Cursor,
    IfMatch,
    Name,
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
from app.domain.card_limits import MAX_FIELDS
from app.services.cards import CardChanges, CardService
from app.services.decks import StudyClock
from app.services.notes import Card, NewNote, Note, NoteChanges, NoteService

router = APIRouter(tags=["notes"], route_class=SecuredRoute)

Reader = Annotated[Access, require_scope(Scope.NOTES_READ)]
Writer = Annotated[Access, require_scope(Scope.NOTES_WRITE)]

FIELDS = (
    "Text of each field by its name. Up to 20,000 characters each, saved as written with `\\n` "
    "line breaks."
)
TAGS = (
    "Up to 50 tags of 1 to 100 characters, without spaces or control characters, saved in NFC "
    "and lower case without repeats. The `leech` tag does not count."
)
SESSION_ERRORS = "400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
WRITE_ERRORS = SESSION_ERRORS + "`origin_rejected` or `csrf_invalid`, "
READ_ERRORS = SESSION_ERRORS + "`origin_rejected`, "
CONTENT_ERRORS = (
    "`note_fields_mismatch`, `invalid_field_text`, `field_too_long`, `invalid_tag`, "
    "`too_many_tags`, `too_many_cards`, `card_too_large`, `note_without_cards`, "
    "`template_unclosed_tag`, `template_invalid_tag`, `template_unbalanced_section`, "
    "`template_front_side_on_front` or `template_unknown_field`"
)


class NoteCreate(RequestModel):
    note_type: Name = Field(description="Id or name of a note type.")
    fields: dict[str, str] = Field(
        max_length=MAX_FIELDS, description=f"{FIELDS} Every field of the type, and no other."
    )
    tags: list[str] = Field(default_factory=list, description=TAGS)


class NoteUpdate(RequestModel):
    fields: dict[str, str] = Field(
        default_factory=dict,
        max_length=MAX_FIELDS,
        description=f"{FIELDS} Only the fields sent change.",
    )
    tags: list[str] = Field(
        default_factory=list, description=f"{TAGS} All the tags; absent keeps them."
    )
    delete_cards: list[UUID] = Field(
        default_factory=list,
        description=(
            "Confirmed card ids. Only listed cards left without a front lose their history."
        ),
    )


class CardUpdate(RequestModel):
    suspended: StrictBool = absent("Keeps the card out of study until it is false again.")
    buried: StrictBool = absent("True keeps it out until the next study day; false brings it back.")
    deck_id: UUID = absent("Moves the card to this deck.")
    reset: Literal[True] = absent(
        "Makes the card new again, at the end of its deck. Its review history stays."
    )


class CardDetail(BaseModel):
    id: UUID
    note_id: UUID
    deck_id: UUID
    template_id: UUID
    ord: int = Field(description="Number of the cloze, or 0.")
    state: Literal["new", "learning", "review", "relearning"]
    due: datetime | None
    interval_days: int
    reps: int
    lapses: int
    last_review: datetime | None
    suspended: bool
    buried: bool = Field(description="Buried for the current study day.")
    buried_until: date | None
    version: int


class NoteDetail(BaseModel):
    id: UUID
    note_type_id: UUID
    fields: dict[str, str]
    tags: list[str]
    cards: list[CardDetail]
    version: int
    created_at: datetime
    updated_at: datetime


class NoteSummary(BaseModel):
    id: UUID
    note_type_id: UUID
    sort_field: str = Field(description="The first field as plain text.")
    tags: list[str]
    version: int
    created_at: datetime
    updated_at: datetime


class NoteList(BaseModel):
    items: list[NoteSummary]
    next_cursor: str | None


def _notes(request: Request, access: Access) -> NoteService:
    return NoteService(request.app.state.session_factory, request.app.state.clock, _study(access))


def _study(access: Access) -> StudyClock:
    return StudyClock(access.user.timezone, access.user.day_start_hour)


def _detail(note: Note) -> NoteDetail:
    return NoteDetail.model_validate(note, from_attributes=True)


def _card(card: Card) -> CardDetail:
    return CardDetail.model_validate(card, from_attributes=True)


@router.post(
    "/decks/{deck_id}/notes",
    status_code=201,
    summary="Create a note and its cards in a deck",
    description=(
        "A note whose first field repeats the one of another note of the same type is refused, "
        "unless the type allows duplicates. "
        f"Errors: {WRITE_ERRORS}404 `deck_not_found` or `note_type_not_found`, "
        "409 `duplicate_note` or `conflict`, 413 `content_too_large`, 422 `validation_error`, "
        f"{CONTENT_ERRORS}."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 413, 422, etag_on=201),
)
async def create_note(
    deck_id: EntityId, note: NoteCreate, access: Writer, request: Request, response: Response
) -> NoteDetail:
    created = await _notes(request, access).create(
        access.user.id,
        deck_id,
        NewNote(note_type=note.note_type, fields=note.fields, tags=note.tags),
    )
    response.headers["ETag"] = etag(created.version)
    return _detail(created)


@router.get(
    "/notes",
    summary="Search notes",
    description=(
        "`q` holds conditions separated by spaces, all of which a note meets; quotes join words. "
        "A word is searched in the first field. `deck:A::B` includes subdecks, `tag:x` is the "
        "exact tag, `note:name` the note type; also `is:new`, `is:due`, `is:suspended`, "
        "`has:image`, `has:audio` and `prop:lapses>3` (`>`, `>=`, `<`, `<=`, `=`, `!=`). "
        "A `-` in front negates a condition. Up to 500 characters and 20 different conditions; a "
        "repeated one counts once. A search takes at most 3 s, and two run at a time for one "
        "user; the next one waits up to 3 s for its turn. "
        f"Errors: {READ_ERRORS}409 `conflict`, 422 `validation_error`, `invalid_cursor`, "
        "`invalid_search`, whose `errors` give the position of the mistake, or "
        "`search_too_slow`."
    ),
    responses=resource_responses(400, 401, 403, 409, 422),
)
async def list_notes(
    access: Reader,
    request: Request,
    q: Annotated[str, Query(description="The search; empty finds every note.")] = "",
    cursor: Cursor = None,
    limit: PageLimit = DEFAULT_PAGE,
) -> NoteList:
    found = await _notes(request, access).page(
        access.user.id,
        q,
        after_of(cursor),
        limit + 1,
        request.app.state.search_turns,
    )
    items, next_cursor = page_of(found, limit)
    return NoteList(
        items=[NoteSummary.model_validate(item, from_attributes=True) for item in items],
        next_cursor=next_cursor,
    )


@router.get(
    "/notes/{note_id}",
    summary="One note with its cards",
    description=f"Errors: {READ_ERRORS}404 `note_not_found`, 422 `validation_error`.",
    responses=resource_responses(400, 401, 403, 404, 422, etag_on=200),
)
async def get_note(
    note_id: EntityId, access: Reader, request: Request, response: Response
) -> NoteDetail:
    note = await _notes(request, access).get(access.user.id, note_id)
    response.headers["ETag"] = etag(note.version)
    return _detail(note)


@router.patch(
    "/notes/{note_id}",
    summary="Change the fields or tags of a note",
    description=(
        "Cards that stay keep their study history and new ones go to the deck of the first card. "
        "A change that would leave existing cards without front is refused with one entry in "
        "`errors` for each, unless `delete_cards` includes all their ids. "
        f"Errors: {WRITE_ERRORS}404 `note_not_found`, 409 `duplicate_note` or `conflict`, "
        "412 `precondition_failed`, 413 `content_too_large`, 422 `validation_error`, "
        f"`edit_empties_card`, {CONTENT_ERRORS}."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 412, 413, 422, etag_on=200),
)
async def change_note(  # noqa: PLR0913, PLR0917
    note_id: EntityId,
    note: NoteUpdate,
    if_match: IfMatch,
    access: Writer,
    request: Request,
    response: Response,
) -> NoteDetail:
    sent = note.model_fields_set
    changed = await _notes(request, access).change(
        access.user.id,
        note_id,
        precondition(if_match),
        NoteChanges(
            fields=note.fields if "fields" in sent else None,
            tags=note.tags if "tags" in sent else None,
            delete_cards=frozenset(note.delete_cards),
        ),
    )
    response.headers["ETag"] = etag(changed.version)
    return _detail(changed)


@router.delete(
    "/notes/{note_id}",
    status_code=204,
    summary="Delete a note with its cards and their history",
    description=(
        f"Errors: {WRITE_ERRORS}404 `note_not_found`, 409 `conflict`, 422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 422),
)
async def delete_note(note_id: EntityId, access: Writer, request: Request) -> None:
    await _notes(request, access).delete(access.user.id, note_id)


@router.patch(
    "/cards/{card_id}",
    summary="Suspend, bury, move or reset a card",
    description=(
        "Only what is sent changes. The cards of a note and their `version` come with the note. "
        f"Errors: {WRITE_ERRORS}404 `card_not_found` or `deck_not_found`, 409 `conflict`, "
        "412 `precondition_failed`, 413 `content_too_large`, 422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 412, 413, 422, etag_on=200),
)
async def change_card(  # noqa: PLR0913, PLR0917
    card_id: EntityId,
    card: CardUpdate,
    if_match: IfMatch,
    access: Writer,
    request: Request,
    response: Response,
) -> CardDetail:
    changed = await CardService(request.app.state.session_factory, request.app.state.clock).change(
        access.user.id,
        card_id,
        precondition(if_match),
        CardChanges(
            suspended=card.suspended,
            buried=card.buried,
            deck_id=card.deck_id,
            reset=card.reset is True,
        ),
        _study(access),
    )
    response.headers["ETag"] = etag(changed.version)
    return _card(changed)
