from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, field_validator

from app.api.access import Access
from app.api.routes import SecuredRoute
from app.api.v1.common import RequestModel, absent, resource_responses
from app.api.v1.dependencies import require_scope
from app.api.v1.params import EntityId
from app.domain.auth.scopes import Scope
from app.domain.scheduling import Rating
from app.domain.study import DEFAULT_BATCH_CARDS, MAX_BATCH_CARDS
from app.services.decks import StudyClock
from app.services.study import Answer, StudyService

router = APIRouter(prefix="/study", tags=["study"], route_class=SecuredRoute)

Student = Annotated[Access, require_scope(Scope.STUDY_WRITE)]
BatchLimit = Annotated[
    int, Query(ge=1, le=MAX_BATCH_CARDS, description="Maximum number of cards in the batch.")
]
State = Literal["new", "learning", "review", "relearning"]

MAX_DURATION_MS = 24 * 60 * 60 * 1000
SESSION_ERRORS = "400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
WRITE_ERRORS = SESSION_ERRORS + "`origin_rejected` or `csrf_invalid`, "
COUNTS = "Cards of the deck that wait today, as in `/decks/{deck_id}/stats`."
COUNTS_DECK = "Deck whose counters come back; absent takes the deck of the card."


class StudyCounts(BaseModel):
    new: int
    learning: int
    review: int


class CardSound(BaseModel):
    media_id: str
    hint: int | None = Field(description="Number of the hint that holds it, or null.")


class AnswerIntervals(BaseModel):
    again: int
    hard: int
    good: int
    easy: int


class StudyCard(BaseModel):
    card_id: UUID
    note_id: UUID
    deck_id: UUID
    version: int = Field(description="To send back as `card_version` with the answer.")
    state: State
    due: datetime | None
    buried: bool = Field(description="Buried for the current study day.")
    front: str = Field(description="Safe HTML made by the API.")
    back: str = Field(description="Safe HTML made by the API.")
    css: str = Field(description="CSS of the note type.")
    audio_front: list[CardSound]
    audio_back: list[CardSound]
    autoplay_audio: bool
    intervals: AnswerIntervals = Field(description="Seconds that each answer would give now.")


class StudyBatch(BaseModel):
    cards: list[StudyCard] = Field(description="In the order to study them.")
    counts: StudyCounts = Field(description=COUNTS)


class ScheduledCard(BaseModel):
    card_id: UUID
    note_id: UUID
    deck_id: UUID
    version: int
    state: State
    due: datetime | None
    buried: bool = Field(description="Buried for the current study day.")
    interval_days: int
    reps: int
    lapses: int
    suspended: bool


class ReviewRequest(RequestModel):
    card_id: UUID
    card_version: int = Field(
        ge=1, le=2**31 - 1, description="The `version` of the card that was answered."
    )
    rating: Rating = Field(description="1 again, 2 hard, 3 good, 4 easy.")
    client_review_id: UUID = Field(
        description="Made by the client for this answer, and repeated in every retry of it."
    )
    duration_ms: int = Field(ge=0, le=MAX_DURATION_MS)
    deck_id: UUID = absent(COUNTS_DECK)

    @field_validator("card_version", "rating", "duration_ms", mode="before")
    @classmethod
    def require_integer(cls, value: object) -> int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("An integer is required.")
        return value


class ReviewResult(BaseModel):
    client_review_id: UUID
    card: ScheduledCard = Field(description="The card as the answer left it.")
    leech: bool = Field(description="True when this answer marked the note as a leech.")
    buried_card_ids: list[UUID] = Field(description="Siblings that this answer buried.")
    counts: StudyCounts = Field(description=COUNTS)


class UndoRequest(RequestModel):
    deck_id: UUID = absent(COUNTS_DECK)


class UndoResult(BaseModel):
    client_review_id: UUID = Field(description="The one of the answer that was undone.")
    rating: Rating
    card: ScheduledCard = Field(description="The card as it is after undoing.")
    counts: StudyCounts = Field(description=COUNTS)


def _service(request: Request) -> StudyService:
    return StudyService(request.app.state.session_factory, request.app.state.clock)


def _clock(access: Access) -> StudyClock:
    return StudyClock(access.user.timezone, access.user.day_start_hour)


@router.get(
    "/decks/{deck_id}/next",
    summary="Next cards to study in a deck and its subdecks",
    description=(
        "The batch also ends before the card that would take its HTML and CSS over 2,000,000 "
        "characters, but it always has the first card. Errors: "
        + SESSION_ERRORS
        + "`origin_rejected`, 404 `deck_not_found`, 409 `conflict`, 422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 422),
)
async def next_cards(
    deck_id: EntityId,
    access: Student,
    request: Request,
    limit: BatchLimit = DEFAULT_BATCH_CARDS,
) -> StudyBatch:
    batch = await _service(request).next_cards(access.user.id, deck_id, limit, _clock(access))
    return StudyBatch.model_validate(batch, from_attributes=True)


@router.post(
    "/reviews",
    summary="Answer a card",
    description=(
        "Everything is saved at once or not at all. A repeat with the same `client_review_id` "
        "answers as the first time, with the counters of now. `card_changed` means that the card "
        "is not as it was when it was read: read the cards again. Errors: "
        + WRITE_ERRORS
        + "404 `card_not_found` or `deck_not_found`, 409 `card_changed`, "
        "`client_review_id_reused` or `conflict`, 413 `content_too_large`, 422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 413, 422),
)
async def review_card(answer: ReviewRequest, access: Student, request: Request) -> ReviewResult:
    result = await _service(request).review(
        access.user.id,
        Answer(
            card_id=answer.card_id,
            card_version=answer.card_version,
            rating=answer.rating,
            client_review_id=answer.client_review_id,
            duration_ms=answer.duration_ms,
            deck_id=answer.deck_id,
        ),
        _clock(access),
    )
    return ReviewResult.model_validate(result, from_attributes=True)


@router.post(
    "/undo",
    summary="Undo the last answer of today",
    description=(
        "Each call undoes one more answer of the current study day. An answer given before the "
        "card was reset is never undone. Errors: "
        + WRITE_ERRORS
        + "404 `deck_not_found`, 409 `nothing_to_undo` or `conflict`, 413 `content_too_large`, "
        "422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 413, 422),
)
async def undo_review(
    access: Student, request: Request, undo: UndoRequest | None = None
) -> UndoResult:
    deck_id = None if undo is None else undo.deck_id
    result = await _service(request).undo(access.user.id, deck_id, _clock(access))
    return UndoResult.model_validate(result, from_attributes=True)
