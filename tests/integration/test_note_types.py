import asyncio
import json
import threading
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.domain.note_type_rules import check_existing_cards
from app.domain.starting_content import STARTING_NOTE_TYPES
from app.services import note_types
from fsrs.scheduler import DEFAULT_PARAMETERS

from tests.integration.api import (
    DECKS,
    NOTE_TYPES,
    PRESETS,
    Api,
    one_after_the_other,
    problem,
    statements,
    waits_for,
)

pytestmark = pytest.mark.anyio

SIMPLE: dict[str, Any] = {
    "name": "Mine",
    "fields": [{"name": "Front"}, {"name": "Back"}],
    "templates": [{"name": "Card", "front": "{{Front}}", "back": "{{Back}}"}],
}
CLOZE: dict[str, Any] = {
    "name": "Holes",
    "kind": "cloze",
    "fields": [{"name": "Text"}, {"name": "Other"}],
    "templates": [{"name": "Card", "front": "{{cloze:Text}}", "back": "{{cloze:Text}}"}],
}
TWO_SIDES: dict[str, Any] = {
    "name": "Both",
    "fields": [{"name": "Front"}, {"name": "Back"}],
    "templates": [
        {"name": "Forward", "front": "{{Front}}", "back": "{{Back}}"},
        {"name": "Backward", "front": "{{Back}}", "back": "{{Front}}"},
    ],
}


HEAVY = ("css", "templates")


def path_of(note_type: dict[str, Any]) -> str:
    return f"{NOTE_TYPES}/{note_type['id']}"


def with_template(front: str, back: str = "{{Back}}") -> dict[str, Any]:
    return SIMPLE | {"templates": [{"name": "Card", "front": front, "back": back}]}


async def reread(api: Api, note_type: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = (await api.get(path_of(note_type))).json()
    return result


async def used(api: Api, body: dict[str, Any], values: list[str]) -> dict[str, Any]:
    note_type = await api.created(NOTE_TYPES, body)
    deck = await api.deck(f"deck of {note_type['name']}")
    note_id = await api.add_note(note_type, values)
    for template in note_type["templates"]:
        ord_ = 1 if note_type["kind"] == "cloze" else 0
        await api.add_card(note_id, deck, template["id"], ord=ord_)
    return note_type


async def test_ac_wp106_the_default_note_types_are_there(api: Api) -> None:
    listed = (await api.get(NOTE_TYPES)).json()
    found = [await reread(api, item) for item in listed["items"]]

    assert [
        (
            item["name"],
            item["kind"],
            tuple(field["name"] for field in item["fields"]),
            tuple((each["name"], each["front"], each["back"]) for each in item["templates"]),
        )
        for item in found
    ] == [
        (
            note_type.name,
            note_type.kind.value,
            note_type.fields,
            tuple((each.name, each.front, each.back) for each in note_type.templates),
        )
        for note_type in STARTING_NOTE_TYPES
    ]


async def test_ac_wp106_note_types_are_paginated_with_a_cursor(api: Api) -> None:
    first = (await api.get(NOTE_TYPES, limit=3)).json()
    second = (await api.get(NOTE_TYPES, limit=3, cursor=first["next_cursor"])).json()

    assert [item["name"] for item in first["items"] + second["items"]] == [
        note_type.name for note_type in STARTING_NOTE_TYPES
    ]
    assert second["next_cursor"] is None


async def test_ac_wp106_note_types_are_created_read_changed_and_deleted(api: Api) -> None:
    body = {
        "name": " Cafe\u0301 ",
        "css": ".card { color: red }\n",
        "fields": [{"name": " Pregu\u0301nta "}],
        "templates": [{"name": " Una\u0301 ", "front": "{{Pregúnta}}", "back": " e\u0301 "}],
    }

    created = await api.post(NOTE_TYPES, body)

    assert created.status_code == 201
    note_type = created.json()
    assert created.headers["etag"] == '"1"'
    assert (note_type["name"], note_type["kind"]) == ("Café", "standard")
    assert note_type["css"] == ".card { color: red }\n"
    assert note_type["allow_duplicates"] is False
    assert note_type["fields"][0]["name"] == "Pregúnta"
    assert note_type["templates"][0]["name"] == "Uná"
    assert note_type["templates"][0]["back"] == " é "
    read = await api.get(path_of(note_type))
    assert read.json() == note_type
    assert read.headers["etag"] == '"1"'

    changed = await api.patch(
        path_of(note_type), {"name": "Tea", "css": "", "allow_duplicates": True}, version=1
    )

    assert changed.headers["etag"] == '"2"'
    assert changed.json() == note_type | {
        "name": "Tea",
        "css": "",
        "allow_duplicates": True,
        "version": 2,
    }
    assert await reread(api, note_type) == changed.json()
    stale = await api.patch(path_of(note_type), {"name": "No"}, version=1)
    assert problem(stale) == (412, "precondition_failed")
    assert (await api.delete(path_of(note_type))).status_code == 204
    assert problem(await api.get(path_of(note_type))) == (404, "note_type_not_found")


async def test_ac_wp106_an_unused_note_type_is_deleted_with_its_fields_and_templates(
    api: Api,
) -> None:
    note_type = await api.created(NOTE_TYPES, TWO_SIDES)
    parts = (
        "SELECT (SELECT count(*) FROM app.note_type_fields), "
        "(SELECT count(*) FROM app.note_type_templates)"
    )
    [(fields, templates)] = await api.site.rows(parts)

    assert (await api.delete(path_of(note_type))).status_code == 204

    assert await api.site.rows(parts) == [(int(str(fields)) - 2, int(str(templates)) - 2)]


async def test_ac_wp106_a_note_type_with_notes_is_not_deleted(api: Api) -> None:
    note_type = await used(api, SIMPLE, ["a", "b"])

    assert problem(await api.delete(path_of(note_type))) == (409, "note_type_in_use")
    assert await reread(api, note_type) == note_type


async def test_ac_wp106_two_note_types_cannot_share_a_name_in_any_case(api: Api) -> None:
    note_type = await api.created(NOTE_TYPES, SIMPLE)

    created = await api.post(NOTE_TYPES, SIMPLE | {"name": "BÁSICA"})
    renamed = await api.patch(path_of(note_type), {"name": "cloze"})

    assert problem(created) == (409, "note_type_name_taken")
    assert problem(renamed) == (409, "note_type_name_taken")


@pytest.mark.parametrize(
    "changes",
    [
        {"fields": []},
        {"templates": []},
        {"fields": [{"name": f"f{number}"} for number in range(51)]},
        {"templates": [{"name": "t", "front": "x", "back": "x"}] * 21},
        {"fields": [{"name": "Front"}, {"name": "a\u0007"}]},
        {"fields": [{"name": "Front"}, {"name": "a\ud800"}]},
        {"fields": [{"name": "Front"}, {"name": "a" * 101}]},
        {"templates": [{"name": "", "front": "x", "back": "x"}]},
        {"templates": [{"name": "t", "front": "a\x00", "back": "x"}]},
        {"templates": [{"name": "t", "front": "x", "back": "a\udfff"}]},
        {"templates": [{"name": "t", "front": "x" * 20_001, "back": "x"}]},
        {"css": "x" * 20_001},
        {"css": "a\x00"},
        {"css": "a\ud800"},
        {"kind": "other"},
        {"allow_duplicates": "yes"},
        {"name": "a\n"},
    ],
)
async def test_ac_wp106_a_note_type_out_of_its_limits_is_refused(
    api: Api, changes: dict[str, Any]
) -> None:
    body = json.dumps(SIMPLE | changes).encode()

    assert problem(await api.send("POST", NOTE_TYPES, body)) == (422, "validation_error")
    assert len((await api.get(NOTE_TYPES)).json()["items"]) == len(STARTING_NOTE_TYPES)


async def test_ac_wp106_the_limits_of_a_note_type_are_accepted(api: Api) -> None:
    note_type = await api.created(
        NOTE_TYPES,
        {
            "name": "n" * 100,
            "css": "x" * 20_000,
            "fields": [{"name": f"f{number}"} for number in range(50)],
            "templates": [
                {"name": "t", "front": "x" * 20_000, "back": "{{f49}}"} for _ in range(20)
            ],
        },
    )

    assert len(note_type["fields"]) == 50
    assert len(note_type["templates"]) == 20


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (SIMPLE | {"fields": [{"name": "Front"}, {"name": "a:b"}]}, "invalid_field_name"),
        (SIMPLE | {"fields": [{"name": "Front"}, {"name": "FrontSide"}]}, "invalid_field_name"),
        (SIMPLE | {"fields": [{"name": "Back"}, {"name": "back"}]}, "duplicate_field_name"),
        (with_template("{{Front"), "template_unclosed_tag"),
        (with_template("{{ }}"), "template_invalid_tag"),
        (with_template("{{#Front}}"), "template_unbalanced_section"),
        (with_template("{{FrontSide}}"), "template_front_side_on_front"),
        (with_template("{{Nothing}}"), "template_unknown_field"),
        (with_template("{{Front}}", "{{^Front}}{{Nothing}}{{/Front}}"), "template_unknown_field"),
        (with_template("{{cloze:Front}}"), "cloze_not_allowed"),
        (with_template("&" * 10_000, "{{FrontSide}}" * 100), "card_too_large"),
        (CLOZE | {"templates": [*CLOZE["templates"], *CLOZE["templates"]]}, "cloze_one_template"),
        (CLOZE | {"templates": [{"name": "c", "front": "{{Text}}", "back": "x"}]}, "cloze_missing"),
    ],
)
async def test_ac_wp106_field_names_and_templates_are_checked(
    api: Api, body: dict[str, Any], code: str
) -> None:
    created = await api.post(NOTE_TYPES, body)

    assert problem(created) == (422, code)
    note_type = await api.created(
        NOTE_TYPES, (CLOZE if body.get("kind") == "cloze" else SIMPLE) | {"name": "Good"}
    )
    changed = await api.patch(
        path_of(note_type), {"fields": body["fields"], "templates": body["templates"]}
    )
    assert problem(changed) == (422, code)
    assert await reread(api, note_type) == note_type


async def test_ac_wp106_a_template_error_names_its_place(api: Api) -> None:
    response = await api.post(NOTE_TYPES, with_template("{{Front}}", "ab {{Nothing}}"))

    assert response.json()["errors"] == [
        {
            "loc": ["body", "templates", 0, "back"],
            "msg": "error at character 3",
            "type": "template_unknown_field",
        }
    ]


async def test_ac_wp106_the_kind_of_a_note_type_never_changes(api: Api) -> None:
    note_type = await api.created(NOTE_TYPES, SIMPLE)

    response = await api.patch(path_of(note_type), {"kind": "cloze"})

    assert problem(response) == (422, "validation_error")
    assert (await reread(api, note_type))["kind"] == "standard"


async def test_ac_wp106_without_notes_fields_and_templates_are_added_removed_and_reordered(
    api: Api,
) -> None:
    note_type = await api.created(NOTE_TYPES, TWO_SIDES)
    front, back = note_type["fields"]
    forward, backward = note_type["templates"]
    swapped = [back | {"name": "Front"}, front | {"name": "Back"}, {"name": "Extra"}]

    response = await api.patch(
        path_of(note_type),
        {
            "fields": swapped,
            "templates": [backward, {"name": "New", "front": "{{Extra}}", "back": "x"}],
        },
    )

    assert response.status_code == 200, response.text
    changed = await reread(api, note_type)
    assert changed == response.json()
    assert [field["name"] for field in changed["fields"]] == ["Front", "Back", "Extra"]
    assert [field["id"] for field in changed["fields"]][:2] == [back["id"], front["id"]]
    assert [item["name"] for item in changed["templates"]] == ["Backward", "New"]
    assert changed["templates"][0]["id"] == backward["id"]
    assert forward["id"] not in {item["id"] for item in changed["templates"]}


async def test_ac_wp106_with_notes_names_and_texts_change_and_names_can_be_swapped(
    api: Api,
) -> None:
    note_type = await used(api, TWO_SIDES, ["cat", "gato"])
    front, back = note_type["fields"]
    forward, backward = note_type["templates"]
    fields = [front | {"name": "Back"}, back | {"name": "Front"}]
    templates = [
        forward | {"name": "Backward", "front": "{{Back}}!", "back": "{{Front}}"},
        backward | {"name": "Forward"},
    ]

    response = await api.patch(path_of(note_type), {"fields": fields, "templates": templates})

    assert response.status_code == 200, response.text
    changed = await reread(api, note_type)
    assert changed["fields"] == fields
    assert changed["templates"] == templates


@pytest.mark.parametrize("change", ["add", "remove", "reorder", "replace"])
@pytest.mark.parametrize("part", ["fields", "templates"])
async def test_ac_wp106_with_notes_the_number_and_order_of_the_parts_are_kept(
    api: Api, part: str, change: str
) -> None:
    body = TWO_SIDES | {
        "templates": [
            {"name": "one", "front": "{{Front}}", "back": "x"},
            {"name": "two", "front": "{{Front}}!", "back": "x"},
        ]
    }
    note_type = await used(api, body, ["cat", "gato"])
    new = {"name": "New"} | ({} if part == "fields" else {"front": "{{Front}}", "back": "x"})
    first, second = note_type[part]
    changed = {
        "add": [first, second, new],
        "remove": [first],
        "reorder": [second, first],
        "replace": [first, {key: value for key, value in second.items() if key != "id"}],
    }[change]

    response = await api.patch(path_of(note_type), {part: changed})

    assert problem(response) == (409, "note_type_in_use")
    assert await reread(api, note_type) == note_type


@pytest.mark.parametrize("part", ["field", "template"])
async def test_ac_wp106_a_part_of_another_type_or_a_repeated_one_is_refused(
    api: Api, part: str
) -> None:
    note_type = await api.created(NOTE_TYPES, SIMPLE)
    other = await api.created(NOTE_TYPES, SIMPLE | {"name": "Other"})
    [own, *rest] = note_type[f"{part}s"]

    for identifier in (other[f"{part}s"][0]["id"], str(uuid4())):
        response = await api.patch(
            path_of(note_type), {f"{part}s": [own | {"id": identifier}, *rest]}
        )
        assert problem(response) == (404, f"{part}_not_found")
    repeated = await api.patch(path_of(note_type), {f"{part}s": [own, own | {"name": "B"}]})
    assert problem(repeated) == (422, f"duplicate_{part}_id")
    assert await reread(api, note_type) == note_type


@pytest.mark.parametrize(
    ("body", "values", "front", "code"),
    [
        (SIMPLE, ["cat", ""], "{{Back}}", "template_empties_card"),
        (SIMPLE, ["cat", ""], "{{^Front}}x{{/Front}}", "template_empties_card"),
        (SIMPLE, ["&" * 20_000, "x"], "{{Front}}" * 11, "card_too_large"),
        (CLOZE, ["{{c1::a}}", "{{c2::b}}"], "x {{cloze:Other}}", "template_empties_card"),
        (
            CLOZE,
            ["{{c1::a}}", "".join(f"{{{{c{number}::x}}}}" for number in range(1, 102))],
            "{{cloze:Text}} {{cloze:Other}}",
            "too_many_cards",
        ),
    ],
)
async def test_ac_wp106_a_template_change_that_breaks_an_existing_note_is_refused(
    api: Api, body: dict[str, Any], values: list[str], front: str, code: str
) -> None:
    note_type = await used(api, body, values)
    [template] = note_type["templates"]

    response = await api.patch(
        path_of(note_type), {"name": "Renamed", "templates": [template | {"front": front}]}
    )

    assert problem(response) == (422, code)
    assert await reread(api, note_type) == note_type


async def test_ac_wp106_swapped_field_names_cannot_empty_an_existing_card(api: Api) -> None:
    note_type = await used(api, SIMPLE, ["cat", ""])
    front, back = note_type["fields"]

    response = await api.patch(
        path_of(note_type), {"fields": [front | {"name": "Back"}, back | {"name": "Front"}]}
    )

    assert problem(response) == (422, "template_empties_card")
    assert await reread(api, note_type) == note_type


async def test_ac_wp106_every_batch_of_notes_is_checked(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(note_types, "NOTES_PER_BATCH", 2)
    note_type = await api.created(NOTE_TYPES, SIMPLE)
    deck = await api.deck("deck")
    [template] = note_type["templates"]
    for back in ("a", "b", "c", "d", ""):
        note_id = await api.add_note(note_type, ["front", back])
        await api.add_card(note_id, deck, template["id"])

    response = await api.patch(
        path_of(note_type), {"templates": [template | {"front": "{{Back}}"}]}
    )

    assert problem(response) == (422, "template_empties_card")


async def test_ac_wp106_the_check_of_existing_notes_runs_outside_the_event_loop(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    note_type = await used(api, SIMPLE, ["cat", "gato"])
    [template] = note_type["templates"]
    started, finish = threading.Event(), threading.Event()
    waited: list[bool] = []

    def held(*arguments: Any) -> None:
        started.set()
        waited.append(finish.wait(timeout=10))
        check_existing_cards(*arguments)

    monkeypatch.setattr(note_types, "check_existing_cards", held)
    change = asyncio.ensure_future(
        api.patch(path_of(note_type), {"templates": [template | {"front": "{{Back}}"}]})
    )
    while not started.is_set():
        assert not change.done()
        await asyncio.sleep(0.01)
    other = await api.get("/api/v1/healthz")
    finish.set()

    assert other.status_code == 200
    assert (await change).status_code == 200
    assert waited == [True]


async def test_ac_wp106_duplicates_cannot_be_turned_off_while_there_are_some(api: Api) -> None:
    note_type = await api.created(NOTE_TYPES, SIMPLE | {"allow_duplicates": True})
    for _ in range(2):
        await api.add_note(note_type, ["a", "b"], allow_duplicates=True, checksum="same")

    response = await api.patch(path_of(note_type), {"allow_duplicates": False, "name": "No"})

    assert problem(response) == (409, "duplicates_exist")
    assert await reread(api, note_type) == note_type


async def test_ac_wp106_a_note_type_that_does_not_exist_is_not_found(api: Api) -> None:
    path = f"{NOTE_TYPES}/{uuid4()}"

    assert problem(await api.get(path)) == (404, "note_type_not_found")
    assert problem(await api.patch(path, {"name": "x"})) == (404, "note_type_not_found")
    assert problem(await api.delete(path)) == (404, "note_type_not_found")
    assert problem(await api.get(f"{DECKS}/{uuid4()}")) == (404, "deck_not_found")


async def test_ac_wp106_two_changes_of_a_note_type_with_one_etag_do_not_lose_either(
    shared_api: Api,
) -> None:
    api = shared_api
    note_type = await api.note_type("Básica")

    first, second = await one_after_the_other(
        api,
        "SELECT 1 FROM app.note_types FOR UPDATE",
        api.patch(path_of(note_type), {"css": "a {}"}, note_type["version"]),
        api.patch(path_of(note_type), {"css": "b {}"}, note_type["version"]),
    )

    assert (first.status_code, second.status_code) == (200, 412)


async def test_ac_wp106_a_change_of_a_note_type_waits_for_a_note_that_is_being_saved(
    shared_api: Api,
) -> None:
    api = shared_api
    note_type = await api.note_type("Básica")

    was_waiting, response = await waits_for(
        api,
        "SELECT 1 FROM app.note_types FOR KEY SHARE",
        api.patch(path_of(note_type), {"css": "a {}"}),
    )

    assert was_waiting
    assert response.status_code == 200


async def test_ac_wp106_every_id_that_the_api_makes_is_a_uuid_of_version_7(api: Api) -> None:
    preset = await api.created(PRESETS, {"name": "a", "fsrs_params": list(DEFAULT_PARAMETERS)})
    deck = await api.created(DECKS, {"name": "a", "preset_id": preset["id"]})
    body = {
        "name": "made",
        "kind": "standard",
        "fields": [{"name": "Front"}],
        "templates": [{"name": "one", "front": "{{Front}}", "back": "x"}],
    }
    note_type = await api.created(NOTE_TYPES, body)
    grown = await api.patch(
        path_of(note_type),
        {
            "fields": [*note_type["fields"], {"name": "Back"}],
            "templates": [
                *note_type["templates"],
                {"name": "two", "front": "{{Back}}", "back": "y"},
            ],
        },
    )
    assert grown.status_code == 200, grown.text
    [(parameters,)] = await api.site.rows(
        "SELECT active_param_set_id FROM app.deck_presets WHERE name = 'a'"
    )

    made = [preset, deck, note_type, *grown.json()["fields"], *grown.json()["templates"]]
    ids = [UUID(item["id"]) for item in made] + [UUID(str(parameters))]

    assert len(set(ids)) == 8
    assert {identifier.version for identifier in ids} == {7}


def small_type(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "fields": [{"name": "F"}],
        "templates": [{"name": "t", "front": "{{F}}", "back": "x"}],
    }


async def test_ac_wp106_a_user_has_at_most_100_note_types_with_the_starting_ones(
    api: Api,
) -> None:
    for number in range(95):
        await api.created(NOTE_TYPES, small_type(f"type {number}"))

    response = await api.post(NOTE_TYPES, small_type("one more"))

    assert problem(response) == (422, "note_type_limit_reached")
    assert await api.site.rows("SELECT count(*) FROM app.note_types") == [(100,)]


async def test_ac_wp106_two_note_types_made_at_once_do_not_pass_the_limit(
    shared_api: Api,
) -> None:
    api = shared_api
    for number in range(94):
        await api.created(NOTE_TYPES, small_type(f"type {number}"))

    first, second = await one_after_the_other(
        api,
        "SELECT 1 FROM app.users FOR UPDATE",
        api.post(NOTE_TYPES, small_type("a")),
        api.post(NOTE_TYPES, small_type("b")),
    )

    assert first.status_code == 201, first.text
    assert problem(second) == (422, "note_type_limit_reached")


async def test_ac_wp106_the_list_of_note_types_has_fields_without_templates_or_css(
    api: Api,
) -> None:
    created = await api.created(NOTE_TYPES, small_type("mine") | {"css": "a {}"})

    items = (await api.get(NOTE_TYPES)).json()["items"]
    [listed] = [item for item in items if item["id"] == created["id"]]
    detail = (await api.get(path_of(created))).json()

    assert listed == {key: value for key, value in created.items() if key not in HEAVY}
    assert detail == created
    assert set(detail) - set(listed) == set(HEAVY)


async def test_ac_wp106_the_list_of_note_types_reads_no_template_and_no_css(
    shared_api: Api,
) -> None:
    api = shared_api
    with statements(api) as sent:
        assert (await api.get(NOTE_TYPES)).status_code == 200

    assert any("note_type_fields" in statement for statement in sent)
    assert not any("note_type_templates" in statement for statement in sent)
    assert not any("css" in statement for statement in sent)
