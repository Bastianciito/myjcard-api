import io
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.domain.starting_content import STARTING_OPTIONS
from fsrs.scheduler import DEFAULT_PARAMETERS, LOWER_BOUNDS_PARAMETERS, UPPER_BOUNDS_PARAMETERS

from tests.integration.api import DECKS, PRESETS, Api, one_after_the_other, problem

pytestmark = pytest.mark.anyio

PARAMETERS = list(DEFAULT_PARAMETERS)
OTHER_PARAMETERS = [UPPER_BOUNDS_PARAMETERS[0], *PARAMETERS[1:]]
PARAMETER_SETS = (
    "SELECT status, parameters->0, id = "
    "(SELECT active_param_set_id FROM app.deck_presets WHERE name = 'Mine') "
    "FROM app.fsrs_param_sets ORDER BY status, id"
)


async def default_preset(api: Api) -> dict[str, Any]:
    items = (await api.get(PRESETS)).json()["items"]
    [preset] = [item for item in items if item["is_default"]]
    result: dict[str, Any] = preset
    return result


async def stored(api: Api) -> list[tuple[object, ...]]:
    return await api.site.rows(
        "SELECT name::text, algorithm, desired_retention, options::text, version "
        "FROM app.deck_presets ORDER BY name"
    )


async def test_ac_wp106_presets_are_created_listed_changed_and_deleted(api: Api) -> None:
    created = await api.post(PRESETS, {"name": " Mine\u3000"})

    assert created.status_code == 201
    preset = created.json()
    assert created.headers["etag"] == '"1"'
    assert preset["name"] == "Mine"
    assert preset["algorithm"] == "fsrs"
    assert preset["desired_retention"] == 0.9
    assert preset["options"] == dict(STARTING_OPTIONS)
    assert preset["fsrs_params"] is None
    assert preset["is_default"] is False
    assert preset["created_at"].endswith("Z")
    listed = (await api.get(PRESETS)).json()
    assert [item["name"] for item in listed["items"]] == ["Predeterminado", "Mine"]
    assert listed["next_cursor"] is None

    changed = await api.patch(
        f"{PRESETS}/{preset['id']}",
        {"name": "Yours", "desired_retention": 0.85, "options": {"new_per_day": 5}},
        version=1,
    )

    assert changed.status_code == 200
    assert changed.headers["etag"] == '"2"'
    assert changed.json()["version"] == 2
    assert changed.json()["name"] == "Yours"
    assert changed.json()["desired_retention"] == 0.85
    assert changed.json()["options"] == dict(STARTING_OPTIONS) | {"new_per_day": 5}
    assert (await api.delete(f"{PRESETS}/{preset['id']}")).status_code == 204
    assert len((await api.get(PRESETS)).json()["items"]) == 1


async def test_ac_wp106_presets_are_paginated_with_a_cursor(api: Api) -> None:
    for number in range(4):
        await api.created(PRESETS, {"name": f"preset {number}"})

    names: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, str | int] = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = (await api.get(PRESETS, **params)).json()
        names += [item["name"] for item in page["items"]]
        pages += 1
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert pages == 3
    assert names == ["Predeterminado", *(f"preset {number}" for number in range(4))]


@pytest.mark.parametrize("cursor", ["x", "!" * 22, "A" * 23, ""])
async def test_ac_wp106_a_cursor_that_was_not_given_is_refused(api: Api, cursor: str) -> None:
    assert problem(await api.get(PRESETS, cursor=cursor)) == (422, "invalid_cursor")


@pytest.mark.parametrize("limit", [0, 201])
async def test_ac_wp106_a_page_has_1_to_200_items(api: Api, limit: int) -> None:
    assert problem(await api.get(PRESETS, limit=limit)) == (422, "validation_error")


@pytest.mark.parametrize("sent", ['"1"', 'W/"2"', "2", '"3"', ""])
async def test_ac_wp106_a_change_with_another_etag_is_refused(api: Api, sent: str) -> None:
    preset = await api.created(PRESETS, {"name": "Mine"})
    path = f"{PRESETS}/{preset['id']}"
    assert (await api.patch(path, {"name": "Mine"}, version=1)).status_code == 200
    before = await stored(api)

    response = await api.patch(path, {"name": "Other"}, version=sent)

    assert problem(response) == (412, "precondition_failed")
    assert await stored(api) == before


async def test_ac_wp106_a_star_among_other_tags_of_if_match_matches_nothing(api: Api) -> None:
    preset = await default_preset(api)

    response = await api.patch(f"{PRESETS}/{preset['id']}", {"name": "b"}, '"9", *')

    assert problem(response) == (412, "precondition_failed")


async def test_ac_wp106_a_change_needs_if_match_and_accepts_a_list_or_any(api: Api) -> None:
    preset = await api.created(PRESETS, {"name": "Mine"})
    path = f"{PRESETS}/{preset['id']}"

    missing = await api.patch(path, {"name": "Other"}, version=None)

    assert problem(missing) == (422, "validation_error")
    assert missing.json()["errors"][0]["loc"] == ["header", "If-Match"]
    assert (await api.patch(path, {}, version='"9", "1"')).status_code == 200
    assert (await api.patch(path, {}, version="*")).json()["version"] == 3


@pytest.mark.parametrize(
    "body",
    [
        {"algorithm": "sm2"},
        {"algorithm": "sm2", "desired_retention": 0.9, "options": {}},
    ],
)
async def test_ac_wp106_a_preset_that_asks_for_sm2_is_refused_with_a_clear_422(
    api: Api, body: dict[str, object]
) -> None:
    preset = await default_preset(api)
    before = await stored(api)

    created = await api.post(PRESETS, {"name": "Mine"} | body)
    changed = await api.patch(f"{PRESETS}/{preset['id']}", body)

    for response in (created, changed):
        assert problem(response) == (422, "algorithm_not_available")
        assert "SM-2 is not available yet" in response.json()["detail"]
    assert await stored(api) == before


@pytest.mark.parametrize(
    "body",
    [
        {"sm2": {}},
        {"starting_ease": 2.5},
        {"options": {"sm2": {}}},
        {"options": {"starting_ease": 2.5}},
        {"options": {"graduating_interval": 1}},
        {"options": {"easy_interval": 4}},
        {"options": {"interval_modifier": 1.0}},
        {"options": {"unknown": 1}},
        {"is_default": False},
        {"algorithm": "anki"},
        {"desired_retention": 0.69},
        {"desired_retention": 0.991},
        {"desired_retention": "0.9"},
        {"desired_retention": None},
        {"options": None},
        {"options": {"new_per_day": -1}},
        {"options": {"new_per_day": 10_000}},
        {"options": {"reviews_per_day": 10_000}},
        {"options": {"reviews_per_day": "20"}},
        {"options": {"new_per_day": True}},
        {"options": {"new_per_day": 1.5}},
        {"options": {"new_per_day": None}},
        {"options": {"learning_steps": [0]}},
        {"options": {"learning_steps": [31_536_001]}},
        {"options": {"learning_steps": [1.5]}},
        {"options": {"learning_steps": [60] * 11}},
        {"options": {"relearning_steps": [-60]}},
        {"options": {"relearning_steps": [60] * 11}},
        {"options": {"maximum_interval": 0}},
        {"options": {"maximum_interval": 36_501}},
        {"options": {"leech_threshold": 0}},
        {"options": {"leech_threshold": 10_000}},
        {"options": {"leech_action": "delete"}},
        {"options": {"new_order": "random"}},
        {"options": {"new_review_mix": "other"}},
        {"options": {"enable_fuzz": 1}},
        {"options": {"autoplay_audio": "yes"}},
        {"fsrs_params": []},
        {"fsrs_params": PARAMETERS[:19]},
        {"fsrs_params": [*PARAMETERS, 1.0]},
        {"fsrs_params": [LOWER_BOUNDS_PARAMETERS[0] / 2, *PARAMETERS[1:]]},
        {"fsrs_params": [*PARAMETERS[:20], UPPER_BOUNDS_PARAMETERS[20] + 1]},
        {"fsrs_params": ["1"] * 21},
    ],
)
async def test_ac_wp106_a_preset_is_checked_when_it_is_saved(
    api: Api, body: dict[str, object]
) -> None:
    preset = await default_preset(api)
    before = await stored(api)

    created = await api.post(PRESETS, {"name": "Mine"} | body)
    changed = await api.patch(f"{PRESETS}/{preset['id']}", body)

    assert problem(created) == (422, "validation_error")
    assert problem(changed) == (422, "validation_error")
    assert await stored(api) == before


@pytest.mark.parametrize("constant", [b"NaN", b"Infinity", b"-Infinity"])
async def test_ac_wp106_a_number_that_is_not_finite_is_refused(api: Api, constant: bytes) -> None:
    body = b'{"name": "Mine", "desired_retention": ' + constant + b"}"

    assert problem(await api.send("POST", PRESETS, body)) == (422, "validation_error")


async def test_ac_wp106_the_ends_of_each_range_are_saved(api: Api) -> None:
    lowest = {
        "new_per_day": 0,
        "reviews_per_day": 0,
        "learning_steps": [],
        "relearning_steps": [1],
        "maximum_interval": 1,
        "leech_threshold": 1,
    }
    highest = {
        "new_per_day": 9999,
        "reviews_per_day": 9999,
        "learning_steps": [31_536_000] * 10,
        "relearning_steps": [],
        "maximum_interval": 36_500,
        "leech_threshold": 9999,
    }

    for name, retention, options, parameters in (
        ("low", 0.70, lowest, list(LOWER_BOUNDS_PARAMETERS)),
        ("high", 0.99, highest, list(UPPER_BOUNDS_PARAMETERS)),
    ):
        preset = await api.created(
            PRESETS,
            {
                "name": name,
                "desired_retention": retention,
                "options": options,
                "fsrs_params": parameters,
            },
        )
        assert preset["options"] == dict(STARTING_OPTIONS) | options
        assert preset["fsrs_params"] == parameters


async def test_ac_wp106_one_set_of_parameters_is_active_and_the_preset_names_it(
    api: Api,
) -> None:
    preset = await api.created(PRESETS, {"name": "Mine", "fsrs_params": PARAMETERS})
    path = f"{PRESETS}/{preset['id']}"
    assert await api.site.rows(PARAMETER_SETS) == [("active", PARAMETERS[0], True)]

    same = await api.patch(path, {"fsrs_params": PARAMETERS})
    other = await api.patch(path, {"fsrs_params": OTHER_PARAMETERS})
    untouched = await api.patch(path, {"name": "Mine"})

    assert same.json()["fsrs_params"] == PARAMETERS
    assert other.json()["fsrs_params"] == untouched.json()["fsrs_params"] == OTHER_PARAMETERS
    listed = (await api.get(PRESETS)).json()["items"]
    assert [item["fsrs_params"] for item in listed] == [None, OTHER_PARAMETERS]
    assert await api.site.rows(PARAMETER_SETS) == [
        ("active", OTHER_PARAMETERS[0], True),
        ("retired", PARAMETERS[0], False),
    ]

    cleared = await api.patch(path, {"fsrs_params": None})

    assert cleared.json()["fsrs_params"] is None
    assert await api.site.rows(
        "SELECT count(*) FILTER (WHERE status = 'active'), "
        "(SELECT count(active_param_set_id) FROM app.deck_presets) FROM app.fsrs_param_sets"
    ) == [(0, 0)]


async def test_ac_wp106_a_preset_is_deleted_with_its_fsrs_parameters(api: Api) -> None:
    preset = await api.created(PRESETS, {"name": "Mine", "fsrs_params": PARAMETERS})
    await api.patch(f"{PRESETS}/{preset['id']}", {"fsrs_params": OTHER_PARAMETERS})

    response = await api.delete(f"{PRESETS}/{preset['id']}")

    assert response.status_code == 204
    assert await api.site.rows("SELECT count(*) FROM app.fsrs_param_sets") == [(0,)]
    assert await api.site.rows("SELECT name::text FROM app.deck_presets") == [("Predeterminado",)]


async def test_ac_wp106_the_default_preset_is_edited_but_never_deleted(api: Api) -> None:
    preset = await default_preset(api)
    path = f"{PRESETS}/{preset['id']}"

    edited = await api.patch(path, {"name": "Diario", "options": {"new_per_day": 1}})

    assert edited.json()["is_default"] is True
    assert problem(await api.delete(path)) == (409, "default_preset")
    assert (await default_preset(api))["name"] == "Diario"


async def test_ac_wp106_a_preset_that_a_deck_uses_is_not_deleted(api: Api) -> None:
    preset = await api.created(PRESETS, {"name": "Mine", "fsrs_params": PARAMETERS})
    await api.created(DECKS, {"name": "A", "preset_id": preset["id"]})

    response = await api.delete(f"{PRESETS}/{preset['id']}")

    assert problem(response) == (409, "preset_in_use")
    assert await api.site.rows(PARAMETER_SETS) == [("active", PARAMETERS[0], True)]


async def test_ac_wp106_two_presets_cannot_share_a_name_in_any_case(api: Api) -> None:
    preset = await api.created(PRESETS, {"name": "Japonés"})

    created = await api.post(PRESETS, {"name": "JAPONE\u0301S"})
    renamed = await api.patch(f"{PRESETS}/{preset['id']}", {"name": "predeterminado"})

    assert problem(created) == (409, "preset_name_taken")
    assert problem(renamed) == (409, "preset_name_taken")


@pytest.mark.parametrize("name", ["", " ", "a" * 101, "a\u0000", "a\nb", "a\ud800", "\udfff"])
async def test_ac_wp106_a_name_that_cannot_be_stored_is_refused_before_the_database(
    api: Api, name: str
) -> None:
    body = ('{"name": "' + name.encode("unicode_escape").decode() + '"}').replace(
        "\\x00", "\\u0000"
    )

    response = await api.send("POST", PRESETS, body.replace("\\n", "\\u000a").encode())

    assert problem(response) == (422, "validation_error")
    assert response.json()["errors"][0]["loc"] == ["body", "name"]


async def test_ac_wp106_an_unknown_key_is_named_in_the_answer_and_not_in_the_log(
    api: Api, log_stream: io.StringIO
) -> None:
    response = await api.post(PRESETS, {"name": "Mine", "PlantedKey": 1})
    surrogate = await api.send("POST", PRESETS, b'{"name": "Mine", "planted\\ud800": 1}')

    assert problem(response) == (422, "validation_error")
    assert response.json()["errors"][0]["loc"] == ["body", "PlantedKey"]
    assert problem(surrogate) == (422, "validation_error")
    assert "PlantedKey" not in log_stream.getvalue()


@pytest.mark.parametrize("path", [f"{PRESETS}/{uuid4()}", f"{PRESETS}/{UUID(int=0)}"])
async def test_ac_wp106_a_preset_that_does_not_exist_is_not_found(api: Api, path: str) -> None:
    assert problem(await api.patch(path, {"name": "x"})) == (404, "preset_not_found")
    assert problem(await api.delete(path)) == (404, "preset_not_found")


async def test_ac_wp106_two_changes_of_a_preset_with_one_etag_do_not_lose_either(
    shared_api: Api,
) -> None:
    api = shared_api
    preset = await api.created(PRESETS, {"name": "a"})
    path = f"{PRESETS}/{preset['id']}"

    first, second = await one_after_the_other(
        api,
        "SELECT 1 FROM app.deck_presets FOR UPDATE",
        api.patch(path, {"name": "b"}, preset["version"]),
        api.patch(path, {"name": "c"}, preset["version"]),
    )

    assert (first.status_code, second.status_code) == (200, 412)


@pytest.mark.parametrize("sent", ['"1-gzip"', '"1-zstd"', '"9", "1-zstd"'])
async def test_ac_wp106_an_etag_with_the_suffix_of_the_proxy_is_the_same_version(
    api: Api, sent: str
) -> None:
    preset = await default_preset(api)

    response = await api.patch(f"{PRESETS}/{preset['id']}", {"name": "b"}, sent)

    assert response.status_code == 200, response.text
    assert response.headers["ETag"] == '"2"'


@pytest.mark.parametrize(
    "sent", ["1", "1-gzip", '"2-gzip"', '"1-br"', '"1-gzip-zstd"', 'W/"1-gzip"', '"1"-gzip']
)
async def test_ac_wp106_another_shape_of_etag_matches_nothing(api: Api, sent: str) -> None:
    preset = await default_preset(api)

    response = await api.patch(f"{PRESETS}/{preset['id']}", {"name": "b"}, sent)

    assert problem(response) == (412, "precondition_failed")


async def test_ac_wp106_a_list_has_50_items_unless_another_limit_is_asked(api: Api) -> None:
    for number in range(50):
        await api.created(PRESETS, {"name": f"preset {number}"})

    first = (await api.get(PRESETS)).json()
    second = (await api.get(PRESETS, cursor=first["next_cursor"])).json()

    ids = [item["id"] for item in first["items"] + second["items"]]
    assert (len(first["items"]), len(second["items"]), second["next_cursor"]) == (50, 1, None)
    assert ids == sorted(ids)


async def test_ac_wp106_there_is_no_route_to_read_one_preset(api: Api) -> None:
    preset = await default_preset(api)

    response = await api.get(f"{PRESETS}/{preset['id']}")

    assert response.status_code == 405


async def test_ac_wp106_a_user_has_at_most_100_presets_with_the_starting_one(api: Api) -> None:
    for number in range(99):
        await api.created(PRESETS, {"name": f"preset {number}"})

    response = await api.post(PRESETS, {"name": "one more"})

    assert problem(response) == (422, "preset_limit_reached")
    assert await api.site.rows("SELECT count(*) FROM app.deck_presets") == [(100,)]


async def test_ac_wp106_two_presets_made_at_once_do_not_pass_the_limit(shared_api: Api) -> None:
    api = shared_api
    for number in range(98):
        await api.created(PRESETS, {"name": f"preset {number}"})

    first, second = await one_after_the_other(
        api,
        "SELECT 1 FROM app.users FOR UPDATE",
        api.post(PRESETS, {"name": "a"}),
        api.post(PRESETS, {"name": "b"}),
    )

    assert first.status_code == 201, first.text
    assert problem(second) == (422, "preset_limit_reached")
