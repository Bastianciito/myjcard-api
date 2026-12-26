from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest

from tests.integration.api import (
    DECKS,
    PRESETS,
    Api,
    one_after_the_other,
    problem,
    statements,
    waits_for,
)

pytestmark = pytest.mark.anyio

WRONG_PATHS = (
    "SELECT child.name::text FROM app.decks child LEFT JOIN app.decks parent "
    "ON parent.id = child.parent_id WHERE ltree2text(child.path) IS DISTINCT FROM "
    "coalesce(ltree2text(parent.path) || '.', '') || replace(child.id::text, '-', '')"
)


async def shape(api: Api) -> dict[str, tuple[str | None, int]]:
    rows = await api.site.rows(
        "SELECT child.name::text, parent.name::text, nlevel(child.path) FROM app.decks child "
        "LEFT JOIN app.decks parent ON parent.id = child.parent_id"
    )
    assert await api.site.rows(WRONG_PATHS) == []
    return {
        str(name): (None if parent is None else str(parent), int(str(depth)))
        for name, parent, depth in rows
    }


async def found(api: Api, name: str) -> list[str]:
    response = await api.get(DECKS, name=name)
    return [item["id"] for item in response.json()["items"]]


async def move(api: Api, deck: dict[str, Any], parent: dict[str, Any] | None) -> httpx.Response:
    parent_id = None if parent is None else parent["id"]
    return await api.patch(f"{DECKS}/{deck['id']}", {"parent_id": parent_id})


async def test_ac_wp106_decks_are_created_read_renamed_and_deleted(api: Api) -> None:
    created = await api.post(DECKS, {"name": " Japone\u0301s "})

    assert created.status_code == 201
    deck = created.json()
    assert created.headers["etag"] == '"1"'
    assert deck["name"] == "Japonés"
    assert deck["parent_id"] is None
    read = await api.get(f"{DECKS}/{deck['id']}")
    assert read.json() == deck
    assert read.headers["etag"] == '"1"'

    renamed = await api.patch(f"{DECKS}/{deck['id']}", {"name": "Kanji"}, version=1)

    assert (renamed.json()["name"], renamed.headers["etag"]) == ("Kanji", '"2"')
    stale = await api.patch(f"{DECKS}/{deck['id']}", {"name": "Other"}, version=1)
    assert problem(stale) == (412, "precondition_failed")
    assert (await api.delete(f"{DECKS}/{deck['id']}")).status_code == 204
    assert problem(await api.get(f"{DECKS}/{deck['id']}")) == (404, "deck_not_found")


async def test_ac_wp106_a_new_deck_takes_the_default_preset_or_the_one_of_its_parent(
    api: Api,
) -> None:
    [default] = (await api.get(PRESETS)).json()["items"]
    mine = await api.created(PRESETS, {"name": "Mine"})

    first = await api.deck("first")
    chosen = await api.created(DECKS, {"name": "chosen", "preset_id": mine["id"]})
    below = await api.deck("below", chosen)
    other = await api.created(
        DECKS, {"name": "other", "parent_id": chosen["id"], "preset_id": default["id"]}
    )

    assert first["preset_id"] == default["id"]
    assert below["preset_id"] == mine["id"]
    assert other["preset_id"] == default["id"]
    changed = await api.patch(f"{DECKS}/{first['id']}", {"preset_id": mine["id"]})
    assert changed.json()["preset_id"] == mine["id"]
    moved = await move(api, first, other)
    assert moved.json()["preset_id"] == mine["id"]


async def test_ac_wp106_a_full_name_finds_its_deck(api: Api) -> None:
    top = await api.deck("Ejemplo")
    middle = await api.deck("Japonés", top)
    bottom = await api.deck("N5: kanji", middle)
    await api.deck("Japonés")

    for name, expected in (
        ("Ejemplo", top),
        ("ejemplo::JAPONE\u0301S", middle),
        (" Ejemplo :: Japonés ::N5: kanji ", bottom),
    ):
        response = await api.get(DECKS, name=name)
        assert response.status_code == 200
        assert response.json() == {"items": [expected], "next_cursor": None}
    for name in ("Kanji", "Ejemplo::Kanji", "Japonés::Ejemplo", "Japonés::Japonés"):
        assert (await api.get(DECKS, name=name)).json() == {"items": [], "next_cursor": None}


@pytest.mark.parametrize("name", ["", "A::", "::A", "A:::B", "a\x00", "::".join("x" * 11)])
async def test_ac_wp106_a_full_name_that_no_deck_can_have_is_refused(api: Api, name: str) -> None:
    assert problem(await api.get(DECKS, name=name)) == (422, "invalid_deck_name")


async def test_ac_wp106_decks_are_paginated_with_a_cursor(api: Api) -> None:
    for number in range(3):
        await api.deck(f"deck {number}")

    first = (await api.get(DECKS, limit=2)).json()
    second = (await api.get(DECKS, limit=2, cursor=first["next_cursor"])).json()

    assert [deck["name"] for deck in first["items"]] == ["deck 0", "deck 1"]
    assert [deck["name"] for deck in second["items"]] == ["deck 2"]
    assert second["next_cursor"] is None


async def test_ac_wp106_sibling_decks_cannot_share_a_name(api: Api) -> None:
    top = await api.deck("Top")
    await api.deck("A", top)
    other = await api.deck("B", top)
    await api.deck("a")

    assert problem(await api.post(DECKS, {"name": "TOP"})) == (409, "deck_name_taken")
    again = await api.post(DECKS, {"name": "a", "parent_id": top["id"]})
    assert problem(again) == (409, "deck_name_taken")
    renamed = await api.patch(f"{DECKS}/{other['id']}", {"name": "a"})
    assert problem(renamed) == (409, "deck_name_taken")
    moved = await api.patch(f"{DECKS}/{other['id']}", {"parent_id": None, "name": "A"})
    assert problem(moved) == (409, "deck_name_taken")
    assert (await shape(api))["B"] == ("Top", 2)


@pytest.mark.parametrize("name", ["", "A::B", ":A", "A:", "a" * 101, "a\t"])
async def test_ac_wp106_a_deck_name_that_cannot_be_used_is_refused(api: Api, name: str) -> None:
    deck = await api.deck("Good")

    assert problem(await api.post(DECKS, {"name": name})) == (422, "validation_error")
    renamed = await api.patch(f"{DECKS}/{deck['id']}", {"name": name})
    assert problem(renamed) == (422, "validation_error")


@pytest.mark.parametrize(
    "body", [{"name": None}, {"preset_id": None}, {"path": "x"}, {"parent_id": "x"}]
)
async def test_ac_wp106_a_change_of_a_deck_with_a_wrong_value_is_refused(
    api: Api, body: dict[str, object]
) -> None:
    deck = await api.deck("A")

    assert problem(await api.patch(f"{DECKS}/{deck['id']}", body)) == (422, "validation_error")


async def test_ac_wp106_a_move_takes_the_subdecks_and_rewrites_their_paths(api: Api) -> None:
    a = await api.deck("a")
    b = await api.deck("b", a)
    c = await api.deck("c", b)
    await api.deck("d", c)
    x = await api.deck("x")
    y = await api.deck("y", x)

    moved = await move(api, b, y)

    assert moved.status_code == 200
    assert moved.json()["parent_id"] == y["id"]
    assert await shape(api) == {
        "a": (None, 1),
        "x": (None, 1),
        "y": ("x", 2),
        "b": ("y", 3),
        "c": ("b", 4),
        "d": ("c", 5),
    }
    assert (await move(api, b, None)).json()["parent_id"] is None
    assert (await shape(api))["d"] == ("c", 3)
    assert (await api.get(DECKS, name="b::c::d")).json()["items"][0]["name"] == "d"


async def test_ac_wp106_a_move_cannot_create_a_cycle(api: Api) -> None:
    a, b, c = await api.chain(3)
    before = await shape(api)

    for target in (a, b, c):
        assert problem(await move(api, a, target)) == (422, "deck_cycle")
    assert await shape(api) == before


async def test_ac_wp106_decks_have_at_most_10_levels(api: Api) -> None:
    chain = await api.chain(10)

    below = await api.post(DECKS, {"name": "eleventh", "parent_id": chain[-1]["id"]})

    assert problem(below) == (422, "deck_too_deep")
    top = await api.deck("top")
    under = await api.deck("under", top)
    assert problem(await move(api, top, chain[-2])) == (422, "deck_too_deep")
    assert problem(await move(api, under, chain[-1])) == (422, "deck_too_deep")
    assert (await shape(api))["top"] == (None, 1)
    assert (await move(api, top, chain[-3])).status_code == 200
    assert (await shape(api))["under"] == ("top", 10)


async def test_ac_wp106_a_user_has_at_most_1000_decks(api: Api) -> None:
    preset = (await api.get(PRESETS)).json()["items"][0]["id"]
    await api.site.change(
        "INSERT INTO app.decks (id, user_id, preset_id, name, path) "
        "SELECT id, :user_id, :preset, 'deck ' || number, text2ltree(replace(id::text, '-', '')) "
        "FROM (SELECT uuidv7() AS id, number FROM generate_series(1, 999) AS number) AS ids",
        user_id=await api.user_id(),
        preset=preset,
    )

    last = await api.post(DECKS, {"name": "the thousandth"})

    assert last.status_code == 201
    refused = await api.post(DECKS, {"name": "one more"})
    assert problem(refused) == (422, "deck_limit_reached")
    assert await api.site.rows("SELECT count(*) FROM app.decks") == [(1000,)]


async def test_ac_wp106_a_deck_is_deleted_with_its_subdecks_only_without_cards(
    api: Api,
) -> None:
    a, b, c = await api.chain(3)
    await api.noted("Básica", c, ["front", "back"])

    for deck in (a, b, c):
        assert problem(await api.delete(f"{DECKS}/{deck['id']}")) == (409, "deck_not_empty")
    assert len(await shape(api)) == 3
    await api.site.change("DELETE FROM app.notes")
    assert (await api.delete(f"{DECKS}/{a['id']}")).status_code == 204
    assert await shape(api) == {}


async def test_ac_wp106_a_deck_that_does_not_exist_is_not_found(api: Api) -> None:
    path = f"{DECKS}/{uuid4()}"
    nothing = {"id": str(uuid4())}
    deck = await api.deck("A")

    assert problem(await api.get(path)) == (404, "deck_not_found")
    assert problem(await api.get(f"{path}/stats")) == (404, "deck_not_found")
    assert problem(await api.patch(path, {"name": "x"})) == (404, "deck_not_found")
    assert problem(await api.delete(path)) == (404, "deck_not_found")
    assert problem(await move(api, deck, nothing)) == (404, "deck_not_found")
    below = await api.post(DECKS, {"name": "x", "parent_id": nothing["id"]})
    assert problem(below) == (404, "deck_not_found")
    created = await api.post(DECKS, {"name": "x", "preset_id": nothing["id"]})
    assert problem(created) == (404, "preset_not_found")
    changed = await api.patch(f"{DECKS}/{deck['id']}", {"preset_id": nothing["id"]})
    assert problem(changed) == (404, "preset_not_found")


async def test_ac_wp106_a_malformed_id_is_a_422(api: Api) -> None:
    assert problem(await api.get(f"{DECKS}/nothing")) == (422, "validation_error")


async def counts(api: Api, deck: dict[str, Any]) -> tuple[int, int, int]:
    response = await api.get(f"{DECKS}/{deck['id']}/stats")
    assert response.status_code == 200
    body = response.json()
    return body["new"], body["learning"], body["review"]


async def test_ac_wp106_the_counters_of_a_deck_follow_the_queue_of_today(api: Api) -> None:
    tight = await api.created(
        PRESETS, {"name": "tight", "options": {"new_per_day": 3, "reviews_per_day": 2}}
    )
    top = await api.created(DECKS, {"name": "top", "preset_id": tight["id"]})
    below = await api.deck("below", top)
    aside = await api.deck("aside")
    note_type = await api.note_type("Básica")
    template = note_type["templates"][0]["id"]
    now: datetime = api.site.clock.now
    day = timedelta(days=1)
    hour = timedelta(hours=1)

    def studied(state: int, due: datetime, interval: timedelta = 5 * day) -> dict[str, object]:
        step = None if state == 2 else 0
        return {"state": state, "due": due, "last_review": due - interval, "step": step}

    async def card(deck: dict[str, Any], **values: object) -> None:
        note_id = await api.add_note(note_type, ["front", "back"])
        await api.add_card(note_id, deck, template, **values)

    assert await counts(api, top) == (0, 0, 0)
    for _ in range(5):
        await card(below)
    await card(below, suspended=True)
    await card(below, buried_until=(now + day).date())
    await card(top, **studied(2, now - day))
    await card(below, **studied(2, now + 10 * hour))
    await card(below, **studied(3, now - hour, 2 * day))
    await card(below, **studied(2, now + 2 * day))
    await card(below, **studied(1, now - hour, timedelta(minutes=10)))
    await card(below, **studied(1, now + timedelta(minutes=20), timedelta(minutes=10)))
    await card(below, **studied(1, now + timedelta(minutes=21), timedelta(minutes=10)))
    await card(aside, **studied(1, now - hour, timedelta(minutes=10)))

    assert await counts(api, top) == (3, 2, 2)
    assert await counts(api, below) == (3, 2, 2)
    assert await counts(api, aside) == (0, 1, 0)


async def test_ac_wp106_answers_of_today_use_up_the_limits_of_the_counters(api: Api) -> None:
    tight = await api.created(
        PRESETS, {"name": "tight", "options": {"new_per_day": 3, "reviews_per_day": 3}}
    )
    deck = await api.created(DECKS, {"name": "top", "preset_id": tight["id"]})
    note_type = await api.note_type("Básica")
    template = note_type["templates"][0]["id"]
    now = api.site.clock.now
    due = now - timedelta(days=1)
    for number in range(4):
        note_id = await api.add_note(note_type, ["front", "back"])
        await api.add_card(note_id, deck, template, new_position=number)
        review = await api.add_note(note_type, ["front", "back"])
        await api.add_card(
            review, deck, template, state=2, due=due, last_review=due - timedelta(days=3)
        )
    [(card_id,)] = await api.site.rows("SELECT id FROM app.cards WHERE state = 2 LIMIT 1")
    insert = (
        "INSERT INTO app.review_logs (user_id, card_id, client_review_id, rating, state_before, "
        "snapshot_before, reviewed_at, duration_ms, undone_at) VALUES (:user_id, :card, "
        "uuidv7(), 3, :state, CAST(:snapshot AS jsonb), :at, 1000, :undone)"
    )
    between = '{"due": "2026-12-23T12:00:00Z", "last_review": "2026-12-22T12:00:00Z"}'
    within = '{"due": "2026-12-23T12:10:00Z", "last_review": "2026-12-23T12:00:00Z"}'
    day_start = now.replace(hour=7)

    async def answered(state: int, snapshot: str, at: datetime, undone: datetime | None) -> None:
        await api.site.change(
            insert,
            user_id=await api.user_id(),
            card=card_id,
            state=state,
            snapshot=snapshot,
            at=at,
            undone=undone,
        )

    await answered(0, "{}", day_start, None)
    await answered(2, "{}", now, None)
    await answered(1, between, now, None)
    await answered(1, within, now, None)
    await answered(0, "{}", day_start - timedelta(seconds=1), None)
    await answered(2, "{}", now, now)

    assert await counts(api, deck) == (2, 0, 1)


DECK_ROWS = "SELECT 1 FROM app.decks FOR UPDATE"


@pytest.mark.parametrize("round_", range(3))
async def test_ac_wp106_two_moves_at_once_leave_no_cycle(shared_api: Api, round_: int) -> None:
    api = shared_api
    a = await api.deck("a")
    b = await api.deck("b")
    under_a = await api.deck("under a", a)
    under_b = await api.deck("under b", b)

    first, second = await one_after_the_other(
        api, DECK_ROWS, move(api, a, under_b), move(api, b, under_a)
    )

    assert (first.status_code, second.status_code) == (200, 422)
    assert problem(second) == (422, "deck_cycle")
    assert await shape(api) == {
        "b": (None, 1),
        "under b": ("b", 2),
        "a": ("under b", 3),
        "under a": ("a", 4),
    }


@pytest.mark.parametrize("move_first", [True, False])
async def test_ac_wp106_a_subdeck_made_during_a_move_gets_the_new_path(
    shared_api: Api, *, move_first: bool
) -> None:
    api = shared_api
    a = await api.deck("a")
    b = await api.deck("b")
    requests = [
        move(api, a, b),
        api.post(DECKS, {"name": "child", "parent_id": a["id"]}),
    ]
    if not move_first:
        requests.reverse()

    first, second = await one_after_the_other(api, DECK_ROWS, *requests)

    assert sorted([first.status_code, second.status_code]) == [200, 201]
    assert await shape(api) == {"b": (None, 1), "a": ("b", 2), "child": ("a", 3)}


@pytest.mark.parametrize(
    ("held", "waits"),
    [
        ("SELECT 1 FROM app.users FOR KEY SHARE", False),
        ("SELECT 1 FROM app.users FOR NO KEY UPDATE", True),
    ],
    ids=["key share", "no key update"],
)
async def test_ac_wp106_a_change_of_decks_locks_the_user_row_for_no_key_update(
    shared_api: Api, held: str, *, waits: bool
) -> None:
    api = shared_api
    was_waiting, response = await waits_for(api, held, api.post(DECKS, {"name": "a"}))

    assert was_waiting is waits
    assert response.status_code == 201


async def test_ac_wp106_a_deck_is_moved_and_given_a_name_taken_where_it_was(api: Api) -> None:
    a = await api.deck("a")
    b = await api.deck("b")
    p = await api.deck("p")

    response = await api.patch(f"{DECKS}/{a['id']}", {"name": "b", "parent_id": p["id"]})

    assert response.status_code == 200, response.text
    assert await found(api, "p::b") == [a["id"]]
    assert await found(api, "b") == [b["id"]]
    await shape(api)


async def test_ac_wp106_a_deck_is_moved_and_leaves_a_name_taken_where_it_goes(api: Api) -> None:
    a = await api.deck("a")
    p = await api.deck("p")
    other = await api.deck("a", p)

    response = await api.patch(f"{DECKS}/{a['id']}", {"name": "c", "parent_id": p["id"]})

    assert response.status_code == 200, response.text
    assert await found(api, "p::c") == [a["id"]]
    assert await found(api, "p::a") == [other["id"]]
    await shape(api)


async def test_ac_wp106_a_card_buried_until_today_counts_and_one_reviewed_today_does_not(
    api: Api,
) -> None:
    deck = await api.deck("a")
    note_type = await api.note_type("Básica")
    template = note_type["templates"][0]["id"]
    now: datetime = api.site.clock.now
    buried = await api.add_note(note_type, ["front", "back"])
    await api.add_card(buried, deck, template, buried_until=now.date())
    reviewed = await api.add_note(note_type, ["front", "back"])
    await api.add_card(
        reviewed,
        deck,
        template,
        state=2,
        due=now - timedelta(hours=1),
        last_review=now - timedelta(hours=2),
    )

    assert await counts(api, deck) == (1, 0, 0)


async def all_counts(api: Api) -> dict[str, tuple[int, int, int]]:
    response = await api.get(f"{DECKS}/stats")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["deck_id"] for item in items] == sorted(item["deck_id"] for item in items)
    return {item["deck_id"]: (item["new"], item["learning"], item["review"]) for item in items}


async def test_ac_wp106_the_counters_of_every_deck_come_in_one_request(api: Api) -> None:
    tight = await api.created(
        PRESETS, {"name": "tight", "options": {"new_per_day": 3, "reviews_per_day": 2}}
    )
    top = await api.created(DECKS, {"name": "top", "preset_id": tight["id"]})
    below = await api.deck("below", top)
    deeper = await api.deck("deeper", below)
    aside = await api.deck("aside")
    empty = await api.deck("empty", aside)
    note_type = await api.note_type("Básica")
    template = note_type["templates"][0]["id"]
    now: datetime = api.site.clock.now
    due = now - timedelta(days=1)
    for deck in (top, below, deeper, aside):
        for values in (
            {},
            {},
            {"state": 2, "due": due, "last_review": due - timedelta(days=3)},
            {"state": 1, "due": due, "last_review": due - timedelta(minutes=10), "step": 0},
        ):
            note_id = await api.add_note(note_type, ["front", "back"])
            await api.add_card(note_id, deck, template, **values)

    everything = await all_counts(api)

    decks = (top, below, deeper, aside, empty)
    assert everything == {deck["id"]: await counts(api, deck) for deck in decks}
    assert everything[top["id"]] == (3, 3, 2)
    assert everything[aside["id"]] == (2, 1, 1)
    assert everything[empty["id"]] == (0, 0, 0)


async def test_ac_wp106_the_counters_of_every_deck_take_the_same_queries(
    shared_api: Api,
) -> None:
    api = shared_api
    assert await all_counts(api) == {}
    parent = await api.deck("a")
    with statements(api) as one:
        await all_counts(api)
    for number in range(20):
        parent = await api.deck(f"deck {number}", parent if number % 5 else None)

    with statements(api) as many:
        assert len(await all_counts(api)) == 21

    assert len(one) == len(many) > 0


async def test_ac_wp107_the_counters_of_every_deck_apply_the_limits_of_the_parents(
    api: Api,
) -> None:
    tight = await api.created(
        PRESETS, {"name": "tight", "options": {"new_per_day": 1, "reviews_per_day": 1}}
    )
    top = await api.created(DECKS, {"name": "top", "preset_id": tight["id"]})
    wide = await api.created(PRESETS, {"name": "wide"})
    below = await api.created(
        DECKS, {"name": "below", "parent_id": top["id"], "preset_id": wide["id"]}
    )
    note_type = await api.note_type("Básica")
    template = note_type["templates"][0]["id"]
    now: datetime = api.site.clock.now
    for number in range(6):
        note_id = await api.add_note(note_type, ["front", "back"], checksum=str(number))
        studied: dict[str, object] = {
            "state": 2,
            "due": now,
            "last_review": now - timedelta(days=2),
        }
        await api.add_card(note_id, below, template, **(studied if number % 2 else {}))

    items = (await api.get(f"{DECKS}/stats")).json()["items"]

    counted = {item["deck_id"]: (item["new"], item["review"]) for item in items}
    assert counted == {top["id"]: (1, 1), below["id"]: (1, 1)}


async def test_ac_wp107_text_after_the_quote_of_if_match_is_not_the_version(api: Api) -> None:
    deck = await api.deck("deck")

    for tag in ('"1"x', '"1" x', '"1-gzip"x', '"1"-gzip'):
        response = await api.patch(f"{DECKS}/{deck['id']}", {"name": "y"}, version=tag)
        assert problem(response) == (412, "precondition_failed"), tag
