from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import AfterValidator, BaseModel, Field, StrictBool, StrictFloat, StrictInt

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
from app.domain.preset_rules import (
    FSRS_PARAMETER_COUNT,
    HIGHEST_RETENTION,
    LONGEST_INTERVAL_DAYS,
    LOWEST_RETENTION,
    MAX_DAILY_LIMIT,
    MAX_LEECH_THRESHOLD,
    MAX_STEP_SECONDS,
    MAX_STEPS,
    Algorithm,
    LeechAction,
    NewOrder,
    check_fsrs_parameters,
)
from app.domain.queue import NewReviewMix
from app.services.presets import NewPreset, Preset, PresetChanges, PresetService

router = APIRouter(prefix="/presets", tags=["presets"], route_class=SecuredRoute)

Reader = Annotated[Access, require_scope(Scope.DECKS_READ)]
Writer = Annotated[Access, require_scope(Scope.DECKS_WRITE)]


def _checked_parameters(value: list[float]) -> list[float]:
    check_fsrs_parameters(value)
    return value


DailyLimit = Annotated[StrictInt, Field(ge=0, le=MAX_DAILY_LIMIT)]
Step = Annotated[StrictInt, Field(ge=1, le=MAX_STEP_SECONDS)]
Steps = Annotated[list[Step], Field(max_length=MAX_STEPS)]
MaximumInterval = Annotated[StrictInt, Field(ge=1, le=LONGEST_INTERVAL_DAYS)]
LeechThreshold = Annotated[StrictInt, Field(ge=1, le=MAX_LEECH_THRESHOLD)]
Retention = Annotated[
    StrictFloat, Field(ge=LOWEST_RETENTION, le=HIGHEST_RETENTION, allow_inf_nan=False)
]
Parameters = Annotated[
    list[StrictFloat],
    Field(
        max_length=FSRS_PARAMETER_COUNT,
        description="21 weights within the bounds of the FSRS library; null uses its own.",
    ),
    AfterValidator(_checked_parameters),
]


class PresetOptionsInput(RequestModel):
    new_per_day: DailyLimit = 20
    reviews_per_day: DailyLimit = 200
    learning_steps: Steps = Field(default_factory=lambda: [60, 600], description="Seconds.")
    relearning_steps: Steps = Field(default_factory=lambda: [600], description="Seconds.")
    maximum_interval: MaximumInterval = LONGEST_INTERVAL_DAYS
    enable_fuzz: StrictBool = True
    bury_new: StrictBool = False
    bury_review: StrictBool = False
    bury_interday: StrictBool = False
    leech_threshold: LeechThreshold = 8
    leech_action: LeechAction = LeechAction.TAG_ONLY
    autoplay_audio: StrictBool = True
    new_order: NewOrder = NewOrder.SEQUENTIAL
    new_review_mix: NewReviewMix = NewReviewMix.MIX


class PresetOptions(BaseModel):
    new_per_day: int
    reviews_per_day: int
    learning_steps: list[int]
    relearning_steps: list[int]
    maximum_interval: int
    enable_fuzz: bool
    bury_new: bool
    bury_review: bool
    bury_interday: bool
    leech_threshold: int
    leech_action: LeechAction
    autoplay_audio: bool
    new_order: NewOrder
    new_review_mix: NewReviewMix


class PresetCreate(RequestModel):
    name: Name
    algorithm: Algorithm = Algorithm.FSRS
    desired_retention: Retention = 0.90
    options: PresetOptionsInput = Field(default_factory=PresetOptionsInput)
    fsrs_params: Parameters | None = absent()


class PresetUpdate(RequestModel):
    name: Name = absent()
    algorithm: Algorithm = absent()
    desired_retention: Retention = absent()
    options: PresetOptionsInput = absent("Only the options sent are changed.")
    fsrs_params: Parameters | None = absent()


class PresetDetail(BaseModel):
    id: UUID
    name: str
    algorithm: Literal["fsrs", "sm2"]
    desired_retention: float
    options: PresetOptions
    fsrs_params: list[float] | None
    is_default: bool
    version: int
    created_at: datetime


class PresetList(BaseModel):
    items: list[PresetDetail]
    next_cursor: str | None


def _service(request: Request) -> PresetService:
    return PresetService(request.app.state.session_factory)


def _detail(preset: Preset) -> PresetDetail:
    return PresetDetail.model_validate(preset, from_attributes=True)


@router.get(
    "",
    summary="List study presets",
    description=(
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope` or "
        "`origin_rejected`, "
        "422 `validation_error` or `invalid_cursor`."
    ),
    responses=resource_responses(400, 401, 403, 422),
)
async def list_presets(
    access: Reader, request: Request, cursor: Cursor = None, limit: PageLimit = DEFAULT_PAGE
) -> PresetList:
    found = await _service(request).page(access.user.id, after_of(cursor), limit + 1)
    items, next_cursor = page_of(found, limit)
    return PresetList(items=[_detail(item) for item in items], next_cursor=next_cursor)


@router.post(
    "",
    status_code=201,
    summary="Create a study preset",
    description=(
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
        "`origin_rejected` or `csrf_invalid`, "
        "409 `preset_name_taken` or `conflict`, 413 `content_too_large`, "
        "422 `validation_error`, `algorithm_not_available` or `preset_limit_reached`."
    ),
    responses=resource_responses(400, 401, 403, 409, 413, 422, etag_on=201),
)
async def create_preset(
    preset: PresetCreate, access: Writer, request: Request, response: Response
) -> PresetDetail:
    created = await _service(request).create(
        access.user.id,
        NewPreset(
            name=preset.name,
            algorithm=preset.algorithm,
            desired_retention=preset.desired_retention,
            options=preset.options.model_dump(mode="json"),
            fsrs_params=preset.fsrs_params,
        ),
    )
    response.headers["ETag"] = etag(created.version)
    return _detail(created)


@router.patch(
    "/{preset_id}",
    summary="Change a study preset",
    description=(
        "Only what is sent changes. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
        "`origin_rejected` or `csrf_invalid`, 404 `preset_not_found`, "
        "409 `preset_name_taken` or `conflict`, "
        "412 `precondition_failed`, 413 `content_too_large`, 422 `validation_error` or "
        "`algorithm_not_available`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 412, 413, 422, etag_on=200),
)
async def change_preset(  # noqa: PLR0913, PLR0917
    preset_id: EntityId,
    preset: PresetUpdate,
    if_match: IfMatch,
    access: Writer,
    request: Request,
    response: Response,
) -> PresetDetail:
    sent = preset.model_fields_set
    changed = await _service(request).change(
        access.user.id,
        preset_id,
        precondition(if_match),
        PresetChanges(
            name=preset.name,
            algorithm=preset.algorithm,
            desired_retention=preset.desired_retention,
            options=(
                preset.options.model_dump(mode="json", exclude_unset=True)
                if "options" in sent
                else {}
            ),
            changes_fsrs_params="fsrs_params" in sent,
            fsrs_params=preset.fsrs_params,
        ),
    )
    response.headers["ETag"] = etag(changed.version)
    return _detail(changed)


@router.delete(
    "/{preset_id}",
    status_code=204,
    summary="Delete a study preset",
    description=(
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
        "`origin_rejected` or `csrf_invalid`, 404 `preset_not_found`, "
        "409 `conflict`, `default_preset` or "
        "`preset_in_use`, 422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 422),
)
async def delete_preset(preset_id: EntityId, access: Writer, request: Request) -> None:
    await _service(request).delete(access.user.id, preset_id)
