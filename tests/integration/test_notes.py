import asyncio
import io
import json
import threading
from collections.abc import Callable
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from app.domain.note_rules import clean_tags, plan_cards
from app.services import notes as note_service
from sqlalchemy import text

from tests.integration.api import DECKS, NOTE_TYPES, Api, problem, statements, waiting, waits_for
from tests.integration.notes import (
    BASIC,
    NOTES,
    REVERSED,
    basic,
    card_path,
    cloze,
    create,
    note_path,
    notes_of,
    reread,
    stored,
)

pytestmark = pytest.mark.anyio

STUDY = "UPDATE app.cards SET state = 2, due = now(), last_review = now(), reps = 3 WHERE id = :id"


def kinds_of(note: dict[str, Any]) -> list[tuple[str, int, str]]:
    return [(card["template_id"], card["ord"], card["state"]) for card in note["cards"]]


async def test_ac_wp107_a_note_is_created_with_its_cards_and_read_back(api: Api) -> None:
    deck = await api.deck("deck")
    note_type = await api.note_type(REVERSED)

    response = await api.post(
        notes_of(deck),
        {
            "note_type": REVERSED,
            "fields": {"Reverso": " <b>gato</b>\r\nx ", "Anverso": "**Cafe\u0301** {猫|ねこ}"},
            "tags": ["N5", "animales", "n5"],
        },
    )

    assert response.status_code == 201
    note = response.json()
    assert response.headers["etag"] == '"1"'
    assert note["note_type_id"] == note_type["id"]
    assert note["fields"] == {"Anverso": "**Cafe\u0301** {猫|ねこ}", "Reverso": " <b>gato</b>\nx "}
    assert list(note["fields"]) == ["Anverso", "Reverso"]
    assert note["tags"] == ["n5", "animales"]
    assert note["version"] == 1
    assert kinds_of(note) == [(template["id"], 0, "new") for template in note_type["templates"]]
    first = note["cards"][0]
    assert (first["deck_id"], first["note_id"], first["version"]) == (deck["id"], note["id"], 1)
    assert (first["due"], first["suspended"], first["buried_until"], first["reps"]) == (
        None,
        False,
        None,
        0,
    )
    again = await api.get(note_path(note))
    assert (again.json(), again.headers["etag"]) == (note, '"1"')
    [(sort_field, digest)] = await api.site.rows("SELECT sort_field, checksum FROM app.notes")
    assert sort_field == "Café 猫"
    assert digest == sha256("**Café** {猫|ねこ}".encode()).digest()


async def test_ac_wp107_new_cards_go_to_the_end_of_the_deck(api: Api) -> None:
    deck, other = await api.deck("deck"), await api.deck("other")
    body = {"note_type": REVERSED, "fields": {"Anverso": "a", "Reverso": "b"}}
    await create(api, deck, body)
    await create(api, other, basic("c"))
    await create(api, deck, basic("d"))

    rows = await api.site.rows(
        "SELECT d.name::text, c.new_position FROM app.cards c "
        "JOIN app.decks d ON d.id = c.deck_id ORDER BY d.name, c.new_position"
    )

    assert rows == [("deck", 1), ("deck", 2), ("deck", 3), ("other", 1)]


async def test_ac_wp107_a_cloze_note_has_a_card_per_number(api: Api) -> None:
    deck = await api.deck("deck")

    note = await create(api, deck, cloze("{{c3::a}} {{c1::b}} {{c3::c}}"))

    assert [card["ord"] for card in note["cards"]] == [1, 3]


@pytest.mark.parametrize("reference", ["id", "name"])
async def test_ac_wp107_the_note_type_is_given_by_id_or_by_name(api: Api, reference: str) -> None:
    deck = await api.deck("deck")
    note_type = await api.note_type(BASIC)
    given = note_type["id"] if reference == "id" else "básica"

    note = await create(api, deck, basic("a") | {"note_type": given})

    assert note["note_type_id"] == note_type["id"]


async def test_ac_wp107_a_type_named_like_an_id_is_found_by_its_name(api: Api) -> None:
    deck = await api.deck("deck")
    name = str(uuid4())
    note_type = await api.created(
        NOTE_TYPES,
        {
            "name": name,
            "fields": [{"name": "F"}],
            "templates": [{"name": "t", "front": "{{F}}", "back": "x"}],
        },
    )

    note = await create(api, deck, {"note_type": name, "fields": {"F": "a"}})

    assert note["note_type_id"] == note_type["id"]


@pytest.mark.parametrize(
    ("change", "code"),
    [({"note_type": "Nothing"}, "note_type_not_found"), ({"note_type": str(uuid4())}, None)],
)
async def test_ac_wp107_an_unknown_note_type_or_deck_is_not_found(
    api: Api, change: dict[str, str], code: str | None
) -> None:
    deck = await api.deck("deck")

    unknown_type = await api.post(notes_of(deck), basic("a") | change)
    unknown_deck = await api.post(notes_of({"id": str(uuid4())}), basic("a"))

    assert problem(unknown_type) == (404, code or "note_type_not_found")
    assert problem(unknown_deck) == (404, "deck_not_found")
    assert await stored(api) == (0, 0)


def holes(count: int) -> str:
    return " ".join(f"{{{{c{number}::x}}}}" for number in range(1, count + 1))


@pytest.mark.parametrize(
    ("body", "code", "loc"),
    [
        (basic("a") | {"fields": {"Anverso": "a"}}, "note_fields_mismatch", None),
        (
            basic("a") | {"fields": {"Anverso": "a", "Reverso": "b", "CardSecret": "c"}},
            "note_fields_mismatch",
            None,
        ),
        (basic("CardSecret\x00"), "invalid_field_text", ["body", "fields", "Anverso"]),
        (basic("a", "CardSecret\udfff"), "invalid_field_text", ["body", "fields", "Reverso"]),
        (basic("x" * 20_001), "field_too_long", ["body", "fields", "Anverso"]),
        (basic("", "CardSecret"), "note_without_cards", None),
        (cloze("CardSecret without holes"), "note_without_cards", None),
        (cloze(holes(101)), "too_many_cards", None),
        (basic("&" * 20_000), "card_too_large", None),
        (basic("a", tags=["Card Secret"]), "invalid_tag", ["body", "tags", 0]),
        (basic("a", tags=[f"t{number}" for number in range(51)]), "too_many_tags", None),
    ],
)
async def test_ac_wp107_a_note_that_cannot_be_is_refused_without_quoting_it(
    api: Api,
    log_stream: io.StringIO,
    body: dict[str, Any],
    code: str,
    loc: list[str | int] | None,
) -> None:
    deck = await api.deck("deck")
    if code == "card_too_large":
        note_type = await api.note_type(BASIC)
        [template] = note_type["templates"]
        await api.patch(
            f"{NOTE_TYPES}/{note_type['id']}",
            {"templates": [template | {"back": "{{Anverso}}" * 11}]},
        )

    response = await api.send("POST", notes_of(deck), json.dumps(body).encode())

    assert problem(response) == (422, code)
    if loc is not None:
        [error] = response.json()["errors"]
        assert (error["loc"], error["type"]) == (loc, code)
    assert "CardSecret" not in response.text.replace('"CardSecret"', "")
    assert "CardSecret" not in log_stream.getvalue()
    assert await stored(api) == (0, 0)


@pytest.mark.parametrize(
    "body",
    [
        {"fields": {"Anverso": "a"}},
        {"note_type": BASIC},
        basic("a") | {"fields": {"CardSecret": 1}},
        basic("a") | {"fields": {"CardSecret\udfff": 1}},
        basic("a") | {"fields": {"CardSecret": "x" * 5} | {str(n): "" for n in range(50)}},
        basic("a") | {"tags": [1]},
        basic("a") | {"deck_id": "x"},
    ],
)
async def test_ac_wp107_a_request_of_the_wrong_shape_logs_no_field_name_sent(
    api: Api, log_stream: io.StringIO, body: dict[str, Any]
) -> None:
    deck = await api.deck("deck")

    response = await api.send("POST", notes_of(deck), json.dumps(body).encode())

    assert problem(response) == (422, "validation_error")
    assert "CardSecret" not in log_stream.getvalue()


async def test_ac_wp107_a_repeated_first_field_is_a_duplicate_of_its_type(api: Api) -> None:
    deck = await api.deck("deck")
    first = await create(api, deck, basic("Café"))

    repeated = await api.post(notes_of(deck), basic("  Cafe\u0301\n", "other"))
    other_type = await api.post(
        notes_of(deck),
        {"note_type": REVERSED, "fields": {"Anverso": "Café", "Reverso": "x"}},
    )
    other_case = await api.post(notes_of(deck), basic("café"))

    assert problem(repeated) == (409, "duplicate_note")
    assert other_type.status_code == other_case.status_code == 201
    assert first["id"] != other_type.json()["id"]
    assert await stored(api) == (3, 4)


async def test_ac_wp107_a_type_that_allows_duplicates_takes_them(api: Api) -> None:
    deck = await api.deck("deck")
    note_type = await api.note_type(BASIC)
    await api.patch(f"{NOTE_TYPES}/{note_type['id']}", {"allow_duplicates": True})

    await create(api, deck, basic("a"))
    await create(api, deck, basic("a"))

    assert await stored(api) == (2, 2)


async def test_ac_wp107_only_the_fields_sent_change_and_the_cards_keep_their_history(
    api: Api,
) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a", "b", tags=["one"]))
    [card] = note["cards"]
    await api.site.change(STUDY, id=UUID(card["id"]))

    response = await api.patch(note_path(note), {"fields": {"Anverso": "z\r\n*z*"}}, version=1)

    assert response.status_code == 200
    changed = response.json()
    assert response.headers["etag"] == '"2"'
    assert changed["fields"] == {"Anverso": "z\n*z*", "Reverso": "b"}
    assert (changed["tags"], changed["version"]) == (["one"], 2)
    assert changed["updated_at"] > note["updated_at"]
    [kept] = changed["cards"]
    assert (kept["id"], kept["state"], kept["reps"]) == (card["id"], "review", 3)
    [(sort_field, digest)] = await api.site.rows("SELECT sort_field, checksum FROM app.notes")
    assert (sort_field, digest) == ("z z", sha256(b"z\n*z*").digest())
    assert await reread(api, note) == changed


async def test_ac_wp107_the_tags_sent_replace_the_tags_of_the_note(api: Api) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a", tags=["one", "two"]))

    changed = (await api.patch(note_path(note), {"tags": ["Three"]})).json()
    emptied = (await api.patch(note_path(note), {"tags": []})).json()

    assert (changed["tags"], emptied["tags"]) == (["three"], [])
    assert emptied["fields"] == note["fields"]
    assert emptied["cards"] == note["cards"]


async def test_ac_wp107_a_new_cloze_number_adds_a_card_to_the_deck_of_the_note(api: Api) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, cloze("{{c1::a}}"))

    changed = (
        await api.patch(note_path(note), {"fields": {"Texto": "{{c1::a}} {{c2::b}}"}})
    ).json()

    first, second = changed["cards"]
    assert first == note["cards"][0]
    assert (second["ord"], second["deck_id"], second["state"]) == (2, deck["id"], "new")


@pytest.mark.parametrize(
    ("body", "fields"),
    [
        (cloze("{{c1::a}} {{c2::b}}"), {"Texto": "{{c1::a}}"}),
        (
            {
                "note_type": "Básica + inversa opcional",
                "fields": {"Anverso": "a", "Reverso": "b", "Inversa": "y"},
            },
            {"Inversa": ""},
        ),
    ],
)
async def test_ac_wp107_an_edit_that_would_empty_an_existing_card_changes_nothing(
    api: Api, body: dict[str, Any], fields: dict[str, str]
) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, body)

    response = await api.patch(note_path(note), {"fields": fields, "tags": ["x"]})

    assert problem(response) == (422, "edit_empties_card")
    assert await reread(api, note) == note


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"fields": {"Other": "x"}}, 422, "note_fields_mismatch"),
        ({"fields": {"Anverso": ""}}, 422, "note_without_cards"),
        ({"fields": {"Anverso": "taken"}}, 409, "duplicate_note"),
        ({"tags": ["a b"]}, 422, "invalid_tag"),
    ],
)
async def test_ac_wp107_a_change_is_checked_like_a_new_note(
    api: Api, change: dict[str, Any], status: int, code: str
) -> None:
    deck = await api.deck("deck")
    await create(api, deck, basic("taken"))
    note = await create(api, deck, basic("a"))

    response = await api.patch(note_path(note), change)

    assert problem(response) == (status, code)
    assert await reread(api, note) == note


async def test_ac_wp107_a_change_of_a_note_needs_its_version(api: Api) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))

    stale = await api.patch(note_path(note), {"tags": ["x"]}, version=2)
    missing = await api.patch(note_path(note), {"tags": ["x"]}, version=None)
    trailing = await api.patch(note_path(note), {"tags": ["x"]}, version='"1"x')
    compressed = await api.patch(note_path(note), {"tags": ["x"]}, version='"1-zstd"')

    assert problem(stale) == problem(trailing) == (412, "precondition_failed")
    assert problem(missing) == (422, "validation_error")
    assert compressed.status_code == 200


async def test_ac_wp107_a_deleted_note_takes_its_cards_and_their_history(api: Api) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))
    await api.site.change(
        "INSERT INTO app.review_logs (user_id, card_id, client_review_id, rating, state_before, "
        "snapshot_before, reviewed_at, duration_ms) "
        "VALUES (:user, :card, uuidv7(), 3, 0, '{}', now(), 1)",
        user=await api.user_id(),
        card=UUID(note["cards"][0]["id"]),
    )

    deleted = await api.delete(note_path(note))

    assert deleted.status_code == 204
    assert await stored(api) == (0, 0)
    assert await api.site.rows("SELECT count(*) FROM app.review_logs") == [(0,)]
    assert problem(await api.get(note_path(note))) == (404, "note_not_found")
    assert problem(await api.delete(note_path(note))) == (404, "note_not_found")
    assert problem(await api.patch(note_path(note), {"tags": []})) == (404, "note_not_found")


async def test_ac_wp107_notes_are_listed_by_id_with_a_cursor(api: Api) -> None:
    deck = await api.deck("deck")
    created = [await create(api, deck, basic(f"**n{number}**")) for number in range(3)]

    first = (await api.get(NOTES, limit=2)).json()
    second = (await api.get(NOTES, limit=2, cursor=first["next_cursor"])).json()

    listed = first["items"] + second["items"]
    assert [item["id"] for item in listed] == [note["id"] for note in created]
    assert [item["sort_field"] for item in listed] == ["n0", "n1", "n2"]
    assert second["next_cursor"] is None
    assert set(listed[0]) == {
        "id",
        "note_type_id",
        "sort_field",
        "tags",
        "version",
        "created_at",
        "updated_at",
    }


async def test_ac_wp107_the_list_of_notes_reads_no_field(api: Api) -> None:
    deck = await api.deck("deck")
    await create(api, deck, basic("a"))

    with statements(api) as sent:
        await api.get(NOTES)

    assert not any("notes.fields" in statement for statement in sent)


async def test_ac_wp107_the_cards_of_a_note_are_rendered_outside_the_event_loop(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    deck = await api.deck("deck")
    started, finish = threading.Event(), threading.Event()
    waited: list[bool] = []

    def held(*arguments: Any) -> Any:
        started.set()
        waited.append(finish.wait(timeout=60))
        return plan_cards(*arguments)

    monkeypatch.setattr(note_service, "plan_cards", held)
    saved = asyncio.ensure_future(api.post(notes_of(deck), basic("a")))
    while not started.is_set():
        assert not saved.done()
        await asyncio.sleep(0.01)
    other = await api.get("/api/v1/healthz")
    finish.set()

    assert other.status_code == 200
    assert (await saved).status_code == 201
    assert waited == [True]


LOCKED_TYPE = "SELECT id FROM app.note_types WHERE name = 'Básica' FOR UPDATE"
SHARED_TYPE = "SELECT id FROM app.note_types WHERE name = 'Básica' FOR SHARE"


async def test_ac_wp107_a_new_note_takes_its_type_for_share_before_it_is_stored(
    shared_api: Api,
) -> None:
    api = shared_api
    deck = await api.deck("deck")

    was_waiting, response = await waits_for(api, LOCKED_TYPE, api.post(notes_of(deck), basic("a")))

    assert (was_waiting, response.status_code) == (True, 201)


async def test_ac_wp107_new_notes_of_a_type_do_not_wait_for_each_other_to_read_it(
    shared_api: Api,
) -> None:
    api = shared_api
    deck = await api.deck("deck")

    was_waiting, response = await waits_for(api, SHARED_TYPE, api.post(notes_of(deck), basic("b")))

    assert (was_waiting, response.status_code) == (False, 201)


async def test_ac_wp107_a_change_of_a_note_reads_its_type_for_share(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))

    was_waiting, response = await waits_for(
        api, LOCKED_TYPE, api.patch(note_path(note), {"fields": {"Anverso": "b"}})
    )

    assert (was_waiting, response.status_code) == (True, 200)


async def test_ac_wp107_two_equal_notes_saved_at_once_leave_one(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")

    responses = await asyncio.gather(*(api.post(notes_of(deck), basic("same")) for _ in range(5)))

    assert sorted(response.status_code for response in responses) == [201, 409, 409, 409, 409]
    assert await stored(api) == (1, 1)


async def test_ac_wp107_notes_saved_at_once_take_their_own_places(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")

    await asyncio.gather(*(api.post(notes_of(deck), basic(f"n{n}")) for n in range(8)))

    rows = await api.site.rows("SELECT new_position FROM app.cards ORDER BY new_position")
    assert [row[0] for row in rows] == list(range(1, 9))


@pytest.mark.parametrize(
    "front", ["x" * 20_000, "猫" * 20_000, " ".join(f"w{number}" for number in range(3_200))]
)
async def test_ac_wp107_the_longest_first_field_is_saved_and_found(api: Api, front: str) -> None:
    deck = await api.deck("deck")

    note = await create(api, deck, basic(front))

    listed = (await api.get(NOTES, q=front[-20:].strip())).json()["items"]
    assert [item["id"] for item in listed] == [note["id"]]


async def test_ac_wp107_a_deck_deleted_while_the_note_is_rendered_is_not_found(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    started, finish = threading.Event(), threading.Event()

    def held(*arguments: Any) -> Any:
        started.set()
        assert finish.wait(timeout=60)
        return plan_cards(*arguments)

    monkeypatch.setattr(note_service, "plan_cards", held)
    saved = asyncio.ensure_future(api.post(notes_of(deck), basic("a")))
    while not started.is_set():
        assert not saved.done()
        await asyncio.sleep(0.01)
    assert (await api.delete(f"{DECKS}/{deck['id']}")).status_code == 204
    finish.set()

    assert problem(await saved) == (404, "deck_not_found")
    assert await stored(api) == (0, 0)


async def test_ac_wp107_a_note_deleted_while_its_change_waits_is_not_found(
    shared_api: Api,
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))

    async with api.site.app.state.session_factory() as holder:
        await holder.execute(text(LOCKED_TYPE))
        async with asyncio.timeout(30):
            task = asyncio.ensure_future(api.patch(note_path(note), {"tags": ["x"]}))
            while await waiting(api) == 0:
                assert not task.done(), task.result().text
        assert (await api.delete(note_path(note))).status_code == 204
        await holder.commit()

    assert problem(await task) == (404, "note_not_found")


def lost(response: httpx.Response) -> list[tuple[list[str | int], str]]:
    return [(item["loc"], item["type"]) for item in response.json()["errors"]]


ANSWERED = (
    "INSERT INTO app.review_logs (user_id, card_id, client_review_id, rating, state_before, "
    "snapshot_before, reviewed_at, duration_ms) "
    "VALUES (:user, :card, uuidv7(), 3, 0, '{}', now(), 1)"
)


async def studied_cloze(api: Api, deck: dict[str, Any]) -> dict[str, Any]:
    note = await create(api, deck, cloze("{{c1::a}} {{c2::b}} {{c3::c}}"))
    for card in note["cards"]:
        await api.site.change(STUDY, id=UUID(card["id"]))
        await api.site.change(ANSWERED, user=await api.user_id(), card=UUID(card["id"]))
    return await reread(api, note)


async def history(api: Api) -> set[str]:
    return {str(row[0]) for row in await api.site.rows("SELECT card_id FROM app.review_logs")}


async def test_ac_wp107_an_edit_that_empties_cards_names_each_and_changes_nothing(
    api: Api,
) -> None:
    deck = await api.deck("deck")
    note = await studied_cloze(api, deck)
    kept, second, third = (card["id"] for card in note["cards"])

    body: dict[str, Any]
    for body in ({}, {"delete_cards": []}, {"delete_cards": [second]}):
        response = await api.patch(
            note_path(note), {"fields": {"Texto": "{{c1::a}}"}, "tags": ["x"]} | body
        )

        assert problem(response) == (422, "edit_empties_card")
        assert lost(response) == [
            (["cards", second], "edit_empties_card"),
            (["cards", third], "edit_empties_card"),
        ]
    assert await reread(api, note) == note
    assert await history(api) == {kept, second, third}


async def test_ac_wp107_delete_cards_deletes_the_emptied_cards_with_their_history(
    api: Api,
) -> None:
    deck = await api.deck("deck")
    note = await studied_cloze(api, deck)
    first, second, third = note["cards"]

    response = await api.patch(
        note_path(note),
        {
            "fields": {"Texto": "{{c2::b}} {{c4::d}}"},
            "delete_cards": [first["id"], second["id"], third["id"], str(uuid4())],
        },
    )

    assert response.status_code == 200, response.text
    cards = response.json()["cards"]
    assert [card["ord"] for card in cards] == [2, 4]
    assert cards[0] == second
    assert cards[1]["state"] == "new"
    assert await history(api) == {second["id"]}
    assert await stored(api) == (1, 2)


@pytest.mark.parametrize("delete_cards", [False, True])
async def test_ac_wp107_a_note_is_never_left_without_cards(api: Api, *, delete_cards: bool) -> None:
    deck = await api.deck("deck")
    note = await studied_cloze(api, deck)

    response = await api.patch(
        note_path(note),
        {
            "fields": {"Texto": "no card"},
            "delete_cards": [card["id"] for card in note["cards"]] if delete_cards else [],
        },
    )

    assert problem(response) == (422, "note_without_cards")
    assert await reread(api, note) == note
    assert len(await history(api)) == 3


@pytest.mark.parametrize("body", [{}, {"tags": []}])
async def test_ac_wp107_delete_cards_alone_deletes_nothing(
    api: Api, body: dict[str, object]
) -> None:
    deck = await api.deck("deck")
    note = await studied_cloze(api, deck)

    response = await api.patch(
        note_path(note), body | {"delete_cards": [card["id"] for card in note["cards"]]}
    )

    assert response.status_code == 200
    assert response.json()["cards"] == note["cards"]
    assert len(await history(api)) == 3


async def test_wp108_delete_cards_requires_a_list_of_ids(api: Api) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))

    for value in ("true", 1, None, True, False, ["invalid"]):
        response = await api.patch(note_path(note), {"delete_cards": value})

        assert problem(response) == (422, "validation_error")


async def test_ac_wp107_added_cards_go_to_the_deck_of_the_first_card(api: Api) -> None:
    deck, other = await api.deck("deck"), await api.deck("other")
    note = await create(api, deck, cloze("{{c1::a}} {{c2::b}}"))
    await api.patch(card_path(note["cards"][1]), {"deck_id": other["id"]})

    response = await api.patch(
        note_path(note), {"fields": {"Texto": "{{c1::a}} {{c2::b}} {{c3::c}}"}}
    )

    assert [card["deck_id"] for card in response.json()["cards"]] == [
        deck["id"],
        other["id"],
        deck["id"],
    ]


async def test_ac_wp107_the_list_holds_a_summary_of_each_note(api: Api) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, basic("**a**", tags=["t"]))

    [item] = (await api.get(NOTES)).json()["items"]

    assert item == {
        "id": note["id"],
        "note_type_id": note["note_type_id"],
        "sort_field": "a",
        "tags": ["t"],
        "version": 1,
        "created_at": note["created_at"],
        "updated_at": note["updated_at"],
    }


async def test_ac_wp107_a_changed_note_is_rendered_and_its_tags_cleaned_off_the_event_loop(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))
    threads: list[int] = []

    def watched(real: Callable[..., Any]) -> Callable[..., Any]:
        def call(*arguments: Any) -> Any:
            threads.append(threading.get_ident())
            return real(*arguments)

        return call

    monkeypatch.setattr(note_service, "plan_cards", watched(plan_cards))
    monkeypatch.setattr(note_service, "clean_tags", watched(clean_tags))

    response = await api.patch(note_path(note), {"fields": {"Anverso": "b"}, "tags": ["x"]})

    assert response.status_code == 200
    assert len(threads) == 2
    assert threading.get_ident() not in threads


NEW_FRONT = (
    "UPDATE app.note_type_templates SET front = '{{#Reverso}}{{Anverso}}{{/Reverso}}' "
    "WHERE note_type_id = (SELECT id FROM app.note_types WHERE name = 'Básica')"
)
NEW_VERSION = "UPDATE app.note_types SET version = version + 1 WHERE name = 'Básica'"


async def test_ac_wp107_a_type_changed_while_a_new_note_waits_for_it_is_checked_again(
    shared_api: Api,
) -> None:
    api = shared_api
    deck = await api.deck("deck")

    async with api.site.app.state.session_factory() as holder:
        await holder.execute(text(LOCKED_TYPE))
        await holder.execute(text(NEW_FRONT))
        await holder.execute(text(NEW_VERSION))
        async with asyncio.timeout(30):
            task = asyncio.ensure_future(api.post(notes_of(deck), basic("a", "")))
            while await waiting(api) == 0:
                assert not task.done(), task.result().text
        await holder.commit()

    assert problem(await task) == (422, "note_without_cards")
    assert await stored(api) == (0, 0)


async def test_ac_wp107_a_card_added_as_the_first_one_is_deleted_goes_to_its_deck(
    api: Api,
) -> None:
    one, two = await api.deck("one"), await api.deck("two")
    note = await create(api, one, cloze("{{c1::a}} {{c2::b}}"))
    await api.patch(card_path(note["cards"][1]), {"deck_id": two["id"]})

    response = await api.patch(
        note_path(note),
        {"fields": {"Texto": "{{c2::b}} {{c3::c}}"}, "delete_cards": [note["cards"][0]["id"]]},
    )

    cards = response.json()["cards"]
    assert [(card["ord"], card["deck_id"]) for card in cards] == [(2, two["id"]), (3, one["id"])]


async def test_ac_wp107_a_new_note_is_cleaned_and_summed_up_off_the_event_loop(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    deck = await api.deck("deck")
    threads: dict[str, int] = {}

    def watched(name: str) -> Callable[..., Any]:
        real = getattr(note_service, name)

        def call(*arguments: Any) -> Any:
            threads[name] = threading.get_ident()
            return real(*arguments)

        return call

    for name in ("clean_tags", "plan_cards", "sort_text", "checksum"):
        monkeypatch.setattr(note_service, name, watched(name))

    await create(api, deck, basic("a", tags=["x"]))

    assert sorted(threads) == ["checksum", "clean_tags", "plan_cards", "sort_text"]
    assert threading.get_ident() not in threads.values()


async def test_wp108_a_template_change_requires_new_confirmation(api: Api) -> None:
    deck = await api.deck("deck")
    kind = await api.created(
        NOTE_TYPES,
        {
            "name": "Three",
            "fields": [{"name": name} for name in ("A", "B", "C")],
            "templates": [
                {"name": name, "front": "{{" + name + "}}", "back": "ok"}
                for name in ("A", "B", "C")
            ],
        },
    )
    note = await create(
        api, deck, {"note_type": kind["id"], "fields": {"A": "a", "B": "b", "C": "c"}}
    )
    for card in note["cards"]:
        await api.site.change(ANSWERED, user=await api.user_id(), card=UUID(card["id"]))
    first, second, third = (card["id"] for card in note["cards"])
    change = {"fields": {"B": ""}}
    initial = await api.patch(note_path(note), change)
    assert lost(initial) == [(["cards", second], "edit_empties_card")]
    templates = kind["templates"]
    templates[2]["front"] = "{{B}}"
    updated = await api.patch(f"{NOTE_TYPES}/{kind['id']}", {"templates": templates})
    assert updated.status_code == 200, updated.text
    refused = await api.patch(note_path(note), change | {"delete_cards": [second]})
    assert problem(refused) == (422, "edit_empties_card")
    assert lost(refused) == [(["cards", id_], "edit_empties_card") for id_ in (second, third)]
    assert await reread(api, note) == note
    assert await history(api) == {first, second, third}
    saved = await api.patch(note_path(note), change | {"delete_cards": [second, third]})
    assert saved.json()["cards"] == [note["cards"][0]]
    assert await history(api) == {first}
