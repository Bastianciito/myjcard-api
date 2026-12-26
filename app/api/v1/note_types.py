from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import AfterValidator, BaseModel, Field, StrictBool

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
from app.domain.note_type_rules import MAX_TYPE_FIELDS, MAX_TYPE_TEMPLATES
from app.domain.starting_content import NoteKind
from app.domain.text_rules import check_stylesheet, clean_source
from app.services.note_types import (
    FieldDraft,
    NewNoteType,
    NoteType,
    NoteTypeChanges,
    NoteTypeService,
    TemplateDraft,
)

router = APIRouter(prefix="/note-types", tags=["note-types"], route_class=SecuredRoute)

Reader = Annotated[Access, require_scope(Scope.NOTES_READ)]
Writer = Annotated[Access, require_scope(Scope.NOTES_WRITE)]
Source = Annotated[
    str,
    AfterValidator(clean_source),
    Field(description="Up to 20,000 characters, saved in NFC."),
]
Stylesheet = Annotated[
    str, AfterValidator(check_stylesheet), Field(description="Up to 20,000 characters of CSS.")
]


class FieldInput(RequestModel):
    name: Name


class TemplateInput(RequestModel):
    name: Name
    front: Source
    back: Source


class FieldUpdate(FieldInput):
    id: UUID = absent("The id of a field of this type; absent makes a new field.")


class TemplateUpdate(TemplateInput):
    id: UUID = absent("The id of a template of this type; absent makes a new template.")


class NoteTypeCreate(RequestModel):
    name: Name
    kind: NoteKind = NoteKind.STANDARD
    css: Stylesheet = ""
    allow_duplicates: StrictBool = False
    fields: list[FieldInput] = Field(min_length=1, max_length=MAX_TYPE_FIELDS)
    templates: list[TemplateInput] = Field(min_length=1, max_length=MAX_TYPE_TEMPLATES)


class NoteTypeUpdate(RequestModel):
    name: Name = absent()
    css: Stylesheet = absent()
    allow_duplicates: StrictBool = absent()
    fields: list[FieldUpdate] = Field(
        default_factory=list,
        min_length=1,
        max_length=MAX_TYPE_FIELDS,
        description="All the fields in their new order; absent keeps them.",
    )
    templates: list[TemplateUpdate] = Field(
        default_factory=list,
        min_length=1,
        max_length=MAX_TYPE_TEMPLATES,
        description="All the templates in their new order; absent keeps them.",
    )


class NoteTypeField(BaseModel):
    id: UUID
    name: str


class NoteTypeTemplate(BaseModel):
    id: UUID
    name: str
    front: str
    back: str


class NoteTypeSummary(BaseModel):
    id: UUID
    name: str
    kind: Literal["standard", "cloze"]
    allow_duplicates: bool
    fields: list[NoteTypeField]
    version: int
    created_at: datetime


class NoteTypeDetail(NoteTypeSummary):
    css: str
    templates: list[NoteTypeTemplate]


class NoteTypeList(BaseModel):
    items: list[NoteTypeSummary]
    next_cursor: str | None


def _service(request: Request) -> NoteTypeService:
    return NoteTypeService(request.app.state.session_factory, request.app.state.template_checks)


def _detail(note_type: NoteType) -> NoteTypeDetail:
    return NoteTypeDetail.model_validate(note_type, from_attributes=True)


@router.get(
    "",
    summary="List note types with their fields",
    description=(
        "Templates and CSS come only with each type. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope` or "
        "`origin_rejected`, "
        "422 `validation_error` or `invalid_cursor`."
    ),
    responses=resource_responses(400, 401, 403, 422),
)
async def list_note_types(
    access: Reader, request: Request, cursor: Cursor = None, limit: PageLimit = DEFAULT_PAGE
) -> NoteTypeList:
    found = await _service(request).page(access.user.id, after_of(cursor), limit + 1)
    items, next_cursor = page_of(found, limit)
    return NoteTypeList(
        items=[NoteTypeSummary.model_validate(item, from_attributes=True) for item in items],
        next_cursor=next_cursor,
    )


@router.post(
    "",
    status_code=201,
    summary="Create a note type",
    description=(
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
        "`origin_rejected` or `csrf_invalid`, 409 `note_type_name_taken` or `conflict`, "
        "413 `content_too_large`, 422 `validation_error`, `note_type_limit_reached`, "
        "`invalid_field_name`, "
        "`duplicate_field_name`, `cloze_one_template`, `cloze_missing`, `cloze_not_allowed`, "
        "`card_too_large`, `template_unclosed_tag`, `template_invalid_tag`, "
        "`template_unbalanced_section`, `template_front_side_on_front` or "
        "`template_unknown_field`."
    ),
    responses=resource_responses(400, 401, 403, 409, 413, 422, etag_on=201),
)
async def create_note_type(
    note_type: NoteTypeCreate, access: Writer, request: Request, response: Response
) -> NoteTypeDetail:
    created = await _service(request).create(
        access.user.id,
        NewNoteType(
            name=note_type.name,
            kind=note_type.kind,
            css=note_type.css,
            allow_duplicates=note_type.allow_duplicates,
            fields=[FieldDraft(None, item.name) for item in note_type.fields],
            templates=[
                TemplateDraft(None, item.name, item.front, item.back)
                for item in note_type.templates
            ],
        ),
    )
    response.headers["ETag"] = etag(created.version)
    return _detail(created)


@router.get(
    "/{note_type_id}",
    summary="One note type",
    description=(
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope` or "
        "`origin_rejected`, "
        "404 `note_type_not_found`, 422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 422, etag_on=200),
)
async def get_note_type(
    note_type_id: EntityId, access: Reader, request: Request, response: Response
) -> NoteTypeDetail:
    note_type = await _service(request).get(access.user.id, note_type_id)
    response.headers["ETag"] = etag(note_type.version)
    return _detail(note_type)


@router.patch(
    "/{note_type_id}",
    summary="Change a note type",
    description=(
        "Only what is sent changes; `kind` never does. With notes, fields and templates keep "
        "their number and order, so every one is sent with its `id`. A changed template is tried "
        "with every note, and one check runs at a time. "
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
        "`origin_rejected` or `csrf_invalid`, 404 `note_type_not_found`, `field_not_found` or "
        "`template_not_found`, 409 `note_type_name_taken`, `note_type_in_use`, "
        "`duplicates_exist` or `conflict`, 412 `precondition_failed`, "
        "413 `content_too_large`, 422 as when "
        "creating, plus `duplicate_field_id`, `duplicate_template_id`, `template_empties_card`, "
        "`too_many_cards` and `note_type_too_large`, when checking the notes takes over 60 s."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 412, 413, 422, etag_on=200),
)
async def change_note_type(  # noqa: PLR0913, PLR0917
    note_type_id: EntityId,
    note_type: NoteTypeUpdate,
    if_match: IfMatch,
    access: Writer,
    request: Request,
    response: Response,
) -> NoteTypeDetail:
    sent = note_type.model_fields_set
    changed = await _service(request).change(
        access.user.id,
        note_type_id,
        precondition(if_match),
        NoteTypeChanges(
            name=note_type.name,
            css=note_type.css,
            allow_duplicates=note_type.allow_duplicates,
            fields=(
                [FieldDraft(item.id, item.name) for item in note_type.fields]
                if "fields" in sent
                else None
            ),
            templates=(
                [
                    TemplateDraft(item.id, item.name, item.front, item.back)
                    for item in note_type.templates
                ]
                if "templates" in sent
                else None
            ),
        ),
    )
    response.headers["ETag"] = etag(changed.version)
    return _detail(changed)


@router.delete(
    "/{note_type_id}",
    status_code=204,
    summary="Delete a note type",
    description=(
        "Errors: 400 `ambiguous_credentials`, 401 `unauthorized`, 403 `insufficient_scope`, "
        "`origin_rejected` or `csrf_invalid`, 404 `note_type_not_found`, "
        "409 `note_type_in_use` or `conflict`, "
        "422 `validation_error`."
    ),
    responses=resource_responses(400, 401, 403, 404, 409, 422),
)
async def delete_note_type(note_type_id: EntityId, access: Writer, request: Request) -> None:
    await _service(request).delete(access.user.id, note_type_id)
