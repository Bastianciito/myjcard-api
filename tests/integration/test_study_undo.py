import pytest

from tests.integration.api import DECKS, Api, problem
from tests.integration.notes import card_path, note_path, reread
from tests.integration.study import (
    AGAIN,
    EASY,
    REVIEWS,
    UNDO,
    a_card,
    answer,
    batch,
    logs,
    review,
    set_options,
    siblings,
    stored_card,
    studied,
    undo,
)

pytestmark = pytest.mark.anyio

SCHEDULING = slice(0, 10)


async def test_wp108_undo_restores_the_snapshot_and_keeps_the_log(api: Api) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    await studied(api, card, state=1, last_review="2026-12-25 11:50+00")
    before = await stored_card(api, card["id"])
    body = answer(card)
    await api.post(REVIEWS, body)

    response = await undo(api)

    assert response.status_code == 200, response.text
    result = response.json()
    assert (result["client_review_id"], result["rating"]) == (body["client_review_id"], 3)
    assert result["card"]["version"] == card["version"] + 2
    assert result["counts"] == {"new": 0, "learning": 1, "review": 0}
    assert (await stored_card(api, card["id"]))[SCHEDULING] == before[SCHEDULING]
    [(_, _, _, undone, _, _)] = await logs(api)
    assert undone is True


async def test_wp108_undo_goes_back_one_answer_at_a_time(api: Api) -> None:
    deck = await api.deck("deck")
    first, second = await a_card(api, deck, "one"), await a_card(api, deck, "two")
    states = [await stored_card(api, first["id"]), await stored_card(api, second["id"])]
    again = (await review(api, first, AGAIN))["card"]
    api.site.clock.advance(seconds=1)
    await review(api, second, EASY)
    api.site.clock.advance(seconds=1)
    await review(api, again | {"id": first["id"]})

    undone = [(await undo(api)).json()["card"]["card_id"] for _ in range(3)]

    assert undone == [first["id"], second["id"], first["id"]]
    assert [await stored_card(api, item["id"]) for item in (first, second)] == [
        (*states[0][:13], 5),
        (*states[1][:13], 3),
    ]
    assert problem(await undo(api)) == (409, "nothing_to_undo")


async def test_wp108_undo_takes_only_answers_of_the_current_study_day(api: Api) -> None:
    deck = await api.deck("deck")
    await review(api, await a_card(api, deck))
    api.site.clock.advance(hours=19)
    await api.visitor.login()

    assert problem(await undo(api)) == (409, "nothing_to_undo")


async def test_wp108_undone_answers_count_no_more(api: Api) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, new_per_day=1)
    card = await a_card(api, deck)
    await review(api, card, EASY)

    result = (await undo(api)).json()

    assert result["counts"] == {"new": 1, "learning": 0, "review": 0}
    assert [item["card_id"] for item in (await batch(api, deck))["cards"]] == [card["id"]]


async def test_wp108_undo_never_restores_the_state_from_before_a_reset(api: Api) -> None:
    deck = await api.deck("deck")
    other, card = await a_card(api, deck, "other"), await a_card(api, deck, "reset")
    await review(api, other)
    api.site.clock.advance(seconds=1)
    await review(api, card)
    reset = (await api.patch(card_path(card), {"reset": True})).json()
    after_reset = await stored_card(api, card["id"])
    api.site.clock.advance(seconds=1)
    await review(api, reset)

    first = (await undo(api)).json()
    state_after_first = await stored_card(api, card["id"])
    second = (await undo(api)).json()
    third = await undo(api)

    assert first["card"]["card_id"] == card["id"]
    assert state_after_first[SCHEDULING] == after_reset[SCHEDULING]
    assert second["card"]["card_id"] == other["id"]
    assert problem(third) == (409, "nothing_to_undo")


async def test_wp108_undo_takes_back_the_buried_siblings_and_the_leech(api: Api) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, bury_new=True, leech_action="suspend")
    note = await siblings(api, deck)
    card = note["cards"][0]
    await studied(api, card, lapses=7)
    await review(api, card, AGAIN)

    await undo(api)

    restored, other = [await stored_card(api, item["id"]) for item in note["cards"]]
    assert (restored[7], restored[10]) == (7, False)
    assert other[11] is None
    assert (await reread(api, note))["tags"] == []


async def test_wp108_undo_keeps_what_was_done_to_the_card_afterwards(api: Api) -> None:
    deck, other = await api.deck("deck"), await api.deck("other")
    await set_options(api, deck, bury_new=True)
    note = await siblings(api, deck)
    card, sibling = note["cards"]
    await api.patch(note_path(note), {"tags": ["leech", "kept"]})
    await review(api, card)
    await api.patch(card_path(card), {"deck_id": other["id"]})
    await api.patch(card_path(card), {"suspended": True, "buried": True})
    await api.patch(card_path(sibling), {"buried": False})

    result = (await api.post(UNDO, {"deck_id": other["id"]})).json()

    moved = await stored_card(api, card["id"])
    assert result["card"]["buried"] is True
    assert result["card"]["state"] == "new"
    assert (str(moved[12]), moved[10], str(moved[11])) == (other["id"], True, "2026-12-26")
    assert (await stored_card(api, sibling["id"]))[11] is None
    assert (await reread(api, note))["tags"] == ["leech", "kept"]
    assert result["counts"] == (await api.get(f"{DECKS}/{other['id']}/stats")).json()


async def test_wp108_undo_after_the_card_was_deleted_takes_the_one_before(api: Api) -> None:
    deck = await api.deck("deck")
    kept = await a_card(api, deck, "kept")
    note = await siblings(api, deck)
    await review(api, kept)
    api.site.clock.advance(seconds=1)
    await review(api, note["cards"][0])
    await api.delete(note_path(note))

    assert (await undo(api)).json()["card"]["card_id"] == kept["id"]


async def test_wp108_an_undone_answer_sent_again_is_not_applied_again(api: Api) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    body = answer(card)
    first = (await api.post(REVIEWS, body)).json()
    await undo(api)
    before = await stored_card(api, card["id"])

    retried = (await api.post(REVIEWS, body)).json()

    assert retried["card"] == first["card"]
    assert await stored_card(api, card["id"]) == before


async def test_wp108_undo_needs_no_body_and_refuses_an_unknown_deck(api: Api) -> None:
    deck = await api.deck("deck")
    await review(api, await a_card(api, deck))

    unknown = await api.post(UNDO, {"deck_id": "0193f6d0-0000-7000-8000-000000000009"})
    bare = await api.visitor.http.post(UNDO, headers=api.headers())

    assert problem(unknown) == (404, "deck_not_found")
    assert bare.status_code == 200, bare.text
