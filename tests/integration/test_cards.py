from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from tests.integration.api import DECKS, Api, problem
from tests.integration.notes import basic, card_path, create, note_path, reread

pytestmark = pytest.mark.anyio

STUDY = (
    "UPDATE app.cards SET state = 3, due = now(), stability = 2, difficulty = 5, step = 0, "
    "interval_days = 4, reps = 9, lapses = 2, last_review = now() WHERE id = :id"
)
STUDIED_FIELDS = ("state", "interval_days", "reps", "lapses")


async def card_of(api: Api, deck: dict[str, Any], front: str = "a") -> dict[str, Any]:
    note = await create(api, deck, basic(front))
    result: dict[str, Any] = note["cards"][0]
    return result


async def changed(api: Api, card: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    response = await api.patch(card_path(card), body)
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


async def stats(api: Api, deck: dict[str, Any]) -> dict[str, int]:
    result: dict[str, int] = (await api.get(f"{DECKS}/{deck['id']}/stats")).json()
    return result


async def position(api: Api, card: dict[str, Any]) -> object:
    rows = await api.site.rows("SELECT id::text, new_position FROM app.cards")
    return {str(identifier): place for identifier, place in rows}[card["id"]]


async def test_ac_wp107_a_card_is_suspended_and_brought_back(api: Api) -> None:
    deck = await api.deck("deck")
    card = await card_of(api, deck)

    response = await api.patch(card_path(card), {"suspended": True}, version=1)

    assert response.headers["etag"] == '"2"'
    assert (response.json()["suspended"], response.json()["version"]) == (True, 2)
    assert (await stats(api, deck))["new"] == 0
    assert (await changed(api, card, {"suspended": False}))["suspended"] is False
    assert (await stats(api, deck))["new"] == 1


async def test_ac_wp107_a_buried_card_waits_until_the_next_study_day(api: Api) -> None:
    deck = await api.deck("deck")
    card = await card_of(api, deck)
    await api.site.change("UPDATE app.users SET timezone = 'Pacific/Auckland', day_start_hour = 4")
    buried = await changed(api, card, {"buried": True})

    assert buried["buried_until"] == "2026-12-26"
    assert (await stats(api, deck))["new"] == 0
    api.site.clock.advance(days=1)
    assert (await stats(api, deck))["new"] == 1
    assert (await changed(api, card, {"buried": False}))["buried_until"] is None


async def test_ac_wp107_a_moved_card_goes_to_the_end_of_its_new_deck(api: Api) -> None:
    deck, other = await api.deck("deck"), await api.deck("other")
    card = await card_of(api, deck)
    await card_of(api, other, "b")
    await card_of(api, other, "c")

    moved = await changed(api, card, {"deck_id": other["id"]})

    assert (moved["deck_id"], moved["state"]) == (other["id"], "new")
    assert await position(api, card) == 3


async def test_ac_wp107_a_moved_studied_card_keeps_its_history(api: Api) -> None:
    deck, other = await api.deck("deck"), await api.deck("other")
    card = await card_of(api, deck)
    await card_of(api, other, "b")
    await card_of(api, other, "c")
    await api.site.change(STUDY, id=UUID(card["id"]))

    moved = await changed(api, card, {"deck_id": other["id"]})

    assert [moved[name] for name in STUDIED_FIELDS] == ["relearning", 4, 9, 2]
    assert await position(api, card) == 1


async def test_ac_wp107_a_reset_card_is_new_at_the_end_of_its_deck(api: Api) -> None:
    deck = await api.deck("deck")
    card = await card_of(api, deck)
    await card_of(api, deck, "b")
    await api.site.change(STUDY, id=UUID(card["id"]))
    await changed(api, card, {"suspended": True})

    reset = await changed(api, card, {"reset": True})

    assert [reset[name] for name in STUDIED_FIELDS] == ["new", 0, 0, 0]
    assert (reset["due"], reset["last_review"], reset["suspended"]) == (None, None, True)
    assert await position(api, card) == 3
    cleared = "SELECT num_nulls(stability, difficulty, step) FROM app.cards WHERE reps = 0"
    assert await api.site.rows(cleared) == [(3,), (3,)]


async def test_ac_wp107_a_change_of_a_card_leaves_its_note_as_it_was(api: Api) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))

    await changed(api, note["cards"][0], {"suspended": True})

    again = await reread(api, note)
    assert (again["version"], again["updated_at"]) == (1, note["updated_at"])
    assert (await api.get(note_path(note))).headers["etag"] == '"1"'


async def test_ac_wp107_a_change_of_a_card_needs_its_version(api: Api) -> None:
    deck = await api.deck("deck")
    card = await card_of(api, deck)

    stale = await api.patch(card_path(card), {"suspended": True}, version=7)
    missing = await api.patch(card_path(card), {"suspended": True}, version=None)

    assert problem(stale) == (412, "precondition_failed")
    assert problem(missing) == (422, "validation_error")


async def test_ac_wp107_an_unknown_card_or_deck_is_not_found(api: Api) -> None:
    deck = await api.deck("deck")
    card = await card_of(api, deck)

    unknown_card = await api.patch(card_path({"id": str(uuid4())}), {"suspended": True})
    unknown_deck = await api.patch(card_path(card), {"deck_id": str(uuid4()), "suspended": True})

    assert problem(unknown_card) == (404, "card_not_found")
    assert problem(unknown_deck) == (404, "deck_not_found")
    assert await api.site.rows("SELECT suspended, version FROM app.cards") == [(False, 1)]


@pytest.mark.parametrize(
    "body",
    [{"reset": False}, {"suspended": "true"}, {"state": 0}, {"deck_id": None}, {"buried": None}],
)
async def test_ac_wp107_a_card_takes_only_its_four_changes(
    api: Api, body: dict[str, object]
) -> None:
    deck = await api.deck("deck")
    card = await card_of(api, deck)

    response: httpx.Response = await api.patch(card_path(card), body)

    assert problem(response) == (422, "validation_error")


async def suspended_cards(api: Api, deck: dict[str, Any]) -> list[dict[str, Any]]:
    cards = [await card_of(api, deck, f"s{number}") for number in range(5)]
    for card in cards:
        await changed(api, card, {"suspended": True})
    return cards


async def test_ac_wp107_a_new_card_goes_after_the_suspended_new_cards(api: Api) -> None:
    deck = await api.deck("deck")
    cards = await suspended_cards(api, deck)

    later = [await card_of(api, deck, "later 1"), await card_of(api, deck, "later 2")]

    assert [await position(api, card) for card in [*cards, *later]] == list(range(1, 8))


async def test_ac_wp107_a_moved_card_goes_after_the_suspended_new_cards(api: Api) -> None:
    deck, other = await api.deck("deck"), await api.deck("other")
    await suspended_cards(api, deck)
    card = await card_of(api, other)

    await changed(api, card, {"deck_id": deck["id"]})

    assert await position(api, card) == 6


async def test_ac_wp107_a_reset_card_goes_after_the_suspended_new_cards(api: Api) -> None:
    deck = await api.deck("deck")
    cards = await suspended_cards(api, deck)
    await api.site.change(STUDY, id=UUID(cards[0]["id"]))

    await changed(api, cards[0], {"reset": True})

    assert await position(api, cards[0]) == 6


async def test_ac_wp107_a_reset_card_is_not_buried_and_has_no_ease(api: Api) -> None:
    deck = await api.deck("deck")
    card = await card_of(api, deck)
    await api.site.change(
        "UPDATE app.cards SET state = 2, due = now(), last_review = now(), ease_factor = 2.5, "
        "buried_until = date '2030-01-01'"
    )

    reset = await changed(api, card, {"reset": True})

    assert reset["buried_until"] is None
    assert await api.site.rows("SELECT ease_factor FROM app.cards") == [(None,)]


async def test_ac_wp107_a_reset_and_a_move_sent_together_both_happen(api: Api) -> None:
    deck, other = await api.deck("deck"), await api.deck("other")
    card = await card_of(api, deck)
    await card_of(api, other, "b")
    await api.site.change(STUDY, id=UUID(card["id"]))

    moved = await changed(api, card, {"deck_id": other["id"], "reset": True})

    assert (moved["deck_id"], moved["state"]) == (other["id"], "new")
    assert await position(api, card) == 2


async def test_ac_wp107_the_answers_of_today_still_count_after_a_reset(api: Api) -> None:
    deck = await api.created(
        DECKS,
        {
            "name": "deck",
            "preset_id": (
                await api.created("/api/v1/presets", {"name": "one", "options": {"new_per_day": 1}})
            )["id"],
        },
    )
    card = await card_of(api, deck)
    await card_of(api, deck, "b")
    await api.site.change(STUDY, id=UUID(card["id"]))
    await api.site.change(
        "INSERT INTO app.review_logs (user_id, card_id, client_review_id, rating, state_before, "
        "snapshot_before, reviewed_at, duration_ms) "
        "VALUES (:user, :card, uuidv7(), 3, 0, '{}', :now, 1)",
        user=await api.user_id(),
        card=UUID(card["id"]),
        now=api.site.clock.now,
    )

    await changed(api, card, {"reset": True})

    assert (await stats(api, deck))["new"] == 0
    [(logs,)] = await api.site.rows("SELECT count(*) FROM app.review_logs")
    assert logs == 1


async def test_wp108_buried_follows_the_user_day_on_note_and_card(api: Api) -> None:
    deck = await api.deck("deck")
    note = await create(api, deck, basic("day"))
    card = note["cards"][0]
    assert card["buried"] is False
    await api.site.change("UPDATE app.users SET timezone = 'Pacific/Auckland', day_start_hour = 4")
    buried = await changed(api, card, {"buried": True})
    assert buried["buried"] is True
    api.site.clock.advance(hours=2, minutes=59)
    edited = await api.patch(note_path(note), {"tags": ["x"]})
    assert edited.json()["cards"][0]["buried"] is True
    api.site.clock.advance(minutes=1)
    expired = (await reread(api, note))["cards"][0]
    assert expired["buried_until"] == "2026-12-26"
    assert expired["buried"] is False
