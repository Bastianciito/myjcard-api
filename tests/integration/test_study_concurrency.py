import asyncio
import io
import random
from typing import Any

import httpx
import pytest

from tests.integration.api import Api, one_after_the_other, problem, waits_for
from tests.integration.notes import card_path, note_path, reread
from tests.integration.study import (
    AGAIN,
    GOOD,
    REVIEWS,
    UNDO,
    a_card,
    answer,
    batch,
    logs,
    next_of,
    review,
    set_options,
    siblings,
    stored_card,
    studied,
)

pytestmark = pytest.mark.anyio

OWNER_HELD = "SELECT 1 FROM app.users FOR UPDATE"
NOTES_HELD = "SELECT 1 FROM app.notes FOR NO KEY UPDATE"
DECKS_HELD = "SELECT 1 FROM app.decks FOR UPDATE"


def statuses(*responses: httpx.Response) -> list[int]:
    return sorted(response.status_code for response in responses)


async def test_wp108_two_identical_answers_at_once_are_saved_once(shared_api: Api) -> None:
    api = shared_api
    card = await a_card(api, await api.deck("deck"))
    body = answer(card)

    one, two = await one_after_the_other(
        api, OWNER_HELD, api.post(REVIEWS, body), api.post(REVIEWS, body)
    )

    assert statuses(one, two) == [200, 200]
    assert one.json()["card"] == two.json()["card"]
    assert len(await logs(api)) == 1


async def test_wp108_two_different_answers_to_one_card_at_once_apply_one(shared_api: Api) -> None:
    api = shared_api
    card = await a_card(api, await api.deck("deck"))

    one, two = await one_after_the_other(
        api, OWNER_HELD, api.post(REVIEWS, answer(card, AGAIN)), api.post(REVIEWS, answer(card))
    )

    assert statuses(one, two) == [200, 409]
    assert problem(two if two.status_code == 409 else one) == (409, "card_changed")
    assert len(await logs(api)) == 1


async def test_wp108_answers_to_two_siblings_at_once_bury_one_of_them(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    await set_options(api, deck, bury_new=True)
    first, second = (await siblings(api, deck))["cards"]

    one, two = await one_after_the_other(
        api, NOTES_HELD, api.post(REVIEWS, answer(first)), api.post(REVIEWS, answer(second))
    )

    assert statuses(one, two) == [200, 409]
    assert len(await logs(api)) == 1


async def test_wp108_two_undos_at_once_undo_two_answers(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    first, second = await a_card(api, deck, "one"), await a_card(api, deck, "two")
    await review(api, first)
    api.site.clock.advance(seconds=1)
    await review(api, second)

    one, two = await one_after_the_other(api, OWNER_HELD, api.post(UNDO, {}), api.post(UNDO, {}))

    assert statuses(one, two) == [200, 200]
    assert {one.json()["card"]["card_id"], two.json()["card"]["card_id"]} == {
        first["id"],
        second["id"],
    }


async def test_wp108_an_answer_and_an_edit_of_its_note_both_happen(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    note = await siblings(api, deck)
    card = note["cards"][0]
    await studied(api, card, lapses=7)

    one, two = await one_after_the_other(
        api,
        NOTES_HELD,
        api.post(REVIEWS, answer(card, AGAIN)),
        api.patch(note_path(note), {"fields": {"Anverso": "new front"}}),
    )

    assert statuses(one, two) == [200, 200]
    after = await reread(api, note)
    assert (after["tags"], after["fields"]["Anverso"]) == (["leech"], "new front")


async def test_wp108_an_answer_waiting_for_a_deleted_note_is_not_found(shared_api: Api) -> None:
    api = shared_api
    note = await siblings(api, await api.deck("deck"))

    one, two = await one_after_the_other(
        api,
        NOTES_HELD,
        api.delete(note_path(note)),
        api.post(REVIEWS, answer(note["cards"][0])),
    )

    assert (one.status_code, problem(two)) == (204, (404, "card_not_found"))


@pytest.mark.parametrize("change", ["move", "reset"])
async def test_wp108_an_answer_behind_a_move_or_reset_is_a_conflict(
    shared_api: Api, change: str
) -> None:
    api = shared_api
    deck, other = await api.deck("deck"), await api.deck("other")
    card = await a_card(api, deck)
    body: dict[str, Any] = {"deck_id": other["id"]} if change == "move" else {"reset": True}

    one, two = await one_after_the_other(
        api, DECKS_HELD, api.patch(card_path(card), body), api.post(REVIEWS, answer(card))
    )

    assert (one.status_code, problem(two)) == (200, (409, "card_changed"))


async def test_wp108_an_undo_behind_a_reset_takes_another_answer(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    other, card = await a_card(api, deck, "other"), await a_card(api, deck, "reset")
    await review(api, other)
    api.site.clock.advance(seconds=1)
    done = (await review(api, card))["card"]

    one, two = await one_after_the_other(
        api,
        DECKS_HELD,
        api.patch(card_path({"id": card["id"]}), {"reset": True}, done["version"]),
        api.post(UNDO, {}),
    )

    assert statuses(one, two) == [200, 200]
    assert two.json()["card"]["card_id"] == other["id"]
    assert (await stored_card(api, card["id"]))[0] == 0


async def test_wp108_answers_undos_edits_moves_and_resets_together_never_fail(
    shared_api: Api, log_stream: io.StringIO
) -> None:
    api = shared_api
    decks = [await api.deck("deck"), await api.deck("other")]
    await set_options(
        api, decks[0], bury_new=True, bury_review=True, bury_interday=True, leech_threshold=1
    )
    notes = [await siblings(api, decks[0], f"note {number}") for number in range(5)]
    random_numbers = random.Random(108)  # noqa: S311
    responses: list[httpx.Response] = []

    for _ in range(12):
        cards = [card for note in notes for card in (await reread(api, note))["cards"]]
        requests = [api.post(UNDO, {}) for _ in range(3)]
        requests += [
            api.post(REVIEWS, answer(card, random_numbers.choice([AGAIN, GOOD])))
            for card in random_numbers.sample(cards, 6)
        ]
        for card in random_numbers.sample(cards, 2):
            target = random_numbers.choice(decks)["id"]
            requests.append(api.patch(card_path(card), {"deck_id": target}))
        requests.append(api.patch(card_path(random_numbers.choice(cards)), {"reset": True}))
        note = random_numbers.choice(notes)
        requests.append(api.patch(note_path(note), {"tags": ["kept"]}))
        requests.append(api.patch(note_path(note), {"fields": {"Anverso": "edited"}}))
        random_numbers.shuffle(requests)
        async with asyncio.timeout(60):
            responses += await asyncio.gather(*requests)
        api.site.clock.advance(seconds=1)

    assert {response.status_code for response in responses} <= {200, 409}
    reviews = [response for response in responses if response.request.url.path == REVIEWS]
    assert any(response.status_code == 200 for response in reviews)
    assert "db.lock_not_taken" not in log_stream.getvalue()
    await batch(api, decks[0])


async def test_wp108_next_reads_a_note_type_that_is_being_changed_after_it(
    shared_api: Api,
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    await a_card(api, deck)

    was_waiting, response = await waits_for(
        api, "SELECT 1 FROM app.note_types FOR UPDATE", api.get(next_of(deck))
    )

    assert was_waiting
    assert response.status_code == 200


async def test_wp108_an_undo_behind_a_deleted_note_takes_the_one_before(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    kept = await a_card(api, deck, "kept")
    note = await siblings(api, deck)
    await review(api, kept)
    api.site.clock.advance(seconds=1)
    await review(api, note["cards"][0])

    one, two = await one_after_the_other(
        api, NOTES_HELD, api.delete(note_path(note)), api.post(UNDO, {})
    )

    assert statuses(one, two) == [200, 204]
    assert two.json()["card"]["card_id"] == kept["id"]
