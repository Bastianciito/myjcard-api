import json
from collections.abc import Iterator, Sequence
from typing import Any

from app.api.openapi import render_openapi
from app.api.v1.dependencies import RequireScope
from app.api.v1.presets import PresetOptions, PresetOptionsInput
from app.domain.auth.scopes import Scope
from app.domain.starting_content import STARTING_OPTIONS
from fastapi import APIRouter, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel
from starlette.routing import BaseRoute

RESOURCES = (
    "/api/v1/decks",
    "/api/v1/presets",
    "/api/v1/note-types",
    "/api/v1/notes",
    "/api/v1/cards",
    "/api/v1/study",
)
SCOPES = {
    ("GET", "/api/v1/decks"): Scope.DECKS_READ,
    ("GET", "/api/v1/decks/stats"): Scope.DECKS_READ,
    ("GET", "/api/v1/decks/{deck_id}"): Scope.DECKS_READ,
    ("GET", "/api/v1/decks/{deck_id}/stats"): Scope.DECKS_READ,
    ("POST", "/api/v1/decks"): Scope.DECKS_WRITE,
    ("PATCH", "/api/v1/decks/{deck_id}"): Scope.DECKS_WRITE,
    ("DELETE", "/api/v1/decks/{deck_id}"): Scope.DECKS_WRITE,
    ("GET", "/api/v1/presets"): Scope.DECKS_READ,
    ("POST", "/api/v1/presets"): Scope.DECKS_WRITE,
    ("PATCH", "/api/v1/presets/{preset_id}"): Scope.DECKS_WRITE,
    ("DELETE", "/api/v1/presets/{preset_id}"): Scope.DECKS_WRITE,
    ("GET", "/api/v1/note-types"): Scope.NOTES_READ,
    ("GET", "/api/v1/note-types/{note_type_id}"): Scope.NOTES_READ,
    ("POST", "/api/v1/note-types"): Scope.NOTES_WRITE,
    ("PATCH", "/api/v1/note-types/{note_type_id}"): Scope.NOTES_WRITE,
    ("DELETE", "/api/v1/note-types/{note_type_id}"): Scope.NOTES_WRITE,
    ("POST", "/api/v1/decks/{deck_id}/notes"): Scope.NOTES_WRITE,
    ("GET", "/api/v1/notes"): Scope.NOTES_READ,
    ("GET", "/api/v1/notes/{note_id}"): Scope.NOTES_READ,
    ("PATCH", "/api/v1/notes/{note_id}"): Scope.NOTES_WRITE,
    ("DELETE", "/api/v1/notes/{note_id}"): Scope.NOTES_WRITE,
    ("PATCH", "/api/v1/cards/{card_id}"): Scope.NOTES_WRITE,
    ("GET", "/api/v1/study/decks/{deck_id}/next"): Scope.STUDY_WRITE,
    ("POST", "/api/v1/study/reviews"): Scope.STUDY_WRITE,
    ("POST", "/api/v1/study/undo"): Scope.STUDY_WRITE,
}


def scopes_of(dependant: Dependant) -> Iterator[Scope]:
    if isinstance(dependant.call, RequireScope):
        yield dependant.call.scope
    for dependency in dependant.dependencies:
        yield from scopes_of(dependency)


def api_routes(routes: Sequence[BaseRoute]) -> Iterator[tuple[str, str, APIRoute]]:
    for context in iter_route_contexts(routes):
        route = context.original_route
        if isinstance(route, APIRoute):
            for method in route.methods or ():
                yield method, str(context.path_format), route


def test_ac_wp106_each_route_asks_for_the_scope_of_the_spec(app: FastAPI) -> None:
    found = {
        (method, path): list(scopes_of(route.dependant))
        for method, path, route in api_routes(app.routes)
        if path.startswith(RESOURCES)
    }

    assert found == {route: [scope] for route, scope in SCOPES.items()}


def leaving_out(routes: Sequence[BaseRoute]) -> set[str]:
    return {
        path
        for _, path, route in api_routes(routes)
        if route.response_model_exclude_unset or route.response_model_exclude_defaults
    }


def test_ac_wp106_no_route_leaves_fields_out_of_its_answer(app: FastAPI) -> None:
    assert leaving_out(app.routes) == set()


def test_ac_wp106_the_check_sees_a_route_that_leaves_fields_out() -> None:
    router = APIRouter()

    class Answer(BaseModel):
        text: str = ""

    @router.get("/unset", response_model_exclude_unset=True)
    async def unset() -> Answer:
        return Answer()

    @router.get("/defaults", response_model_exclude_defaults=True)
    async def defaults() -> Answer:
        return Answer()

    @router.get("/whole")
    async def whole() -> Answer:
        return Answer()

    assert leaving_out(router.routes) == {"/unset", "/defaults"}


def references(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        if isinstance(node.get("$ref"), str):
            yield node["$ref"].rsplit("/", 1)[-1]
        for value in node.values():
            yield from references(value)
    elif isinstance(node, list):
        for value in node:
            yield from references(value)


def answered_schemas(contract: dict[str, Any]) -> set[str]:
    found = {
        name
        for path, item in contract["paths"].items()
        if path.startswith(RESOURCES)
        for operation in item.values()
        for status, response in operation["responses"].items()
        if status.startswith("2")
        for name in references(response)
    }
    schemas = contract["components"]["schemas"]
    pending = list(found)
    while pending:
        for name in references(schemas[pending.pop()]):
            if name not in found:
                found.add(name)
                pending.append(name)
    return found


def test_ac_wp106_every_field_of_an_answer_is_required_in_the_contract() -> None:
    contract = json.loads(render_openapi())
    schemas = contract["components"]["schemas"]
    answered = answered_schemas(contract)

    assert {"PresetDetail", "PresetOptions", "NoteTypeDetail", "DeckStats"} <= answered
    assert "PresetOptionsInput" not in answered
    for name in answered:
        if "properties" in schemas[name]:
            assert set(schemas[name].get("required", [])) == set(schemas[name]["properties"]), name


def test_ac_wp106_the_options_of_a_new_preset_are_the_ones_of_the_starting_preset() -> None:
    assert PresetOptionsInput().model_dump(mode="json") == dict(STARTING_OPTIONS)
    assert set(PresetOptions.model_fields) == set(STARTING_OPTIONS)


def test_ac_wp106_every_write_declares_the_conflict_of_a_lock_that_takes_too_long() -> None:
    contract = json.loads(render_openapi())
    writes = {
        (method, path): operation
        for path, item in contract["paths"].items()
        for method, operation in item.items()
        if method != "get"
    }

    assert writes
    for route, operation in writes.items():
        schema = operation["responses"]["409"]["content"]["application/problem+json"]["schema"]
        assert schema == {"$ref": "#/components/schemas/Problem"}, route
        assert "`conflict`" in operation["description"], route


def test_ac_wp107_the_codes_of_a_template_change_are_listed_one_by_one() -> None:
    contract = json.loads(render_openapi())

    description = contract["paths"]["/api/v1/note-types/{note_type_id}"]["patch"]["description"]

    assert "`template_empties_card`, `too_many_cards`" in description
