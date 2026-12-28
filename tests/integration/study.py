from typing import Any
from uuid import UUID, uuid4

import httpx

from tests.integration.api import DECKS, PRESETS, Api
from tests.integration.notes import REVERSED, basic, create

REVIEWS = "/api/v1/study/reviews"
UNDO = "/api/v1/study/undo"
AGAIN, HARD, GOOD, EASY = 1, 2, 3, 4

CARD = (
    "SELECT state, step, stability, difficulty, ease_factor, interval_days, reps, lapses, due, "
    "last_review, suspended, buried_until, deck_id, version FROM app.cards WHERE id = '{card}'"
)


def next_of(deck: dict[str, Any]) -> str:
    return f"/api/v1/study/decks/{deck['id']}/next"


def answer(
    card: dict[str, Any], rating: int = GOOD, *, review_id: str | None = None, **more: object
) -> dict[str, Any]:
    return {
        "card_id": card["id"] if "id" in card else card["card_id"],
        "card_version": card["version"],
        "rating": rating,
        "client_review_id": review_id or str(uuid4()),
        "duration_ms": 1200,
    } | more


async def review(api: Api, card: dict[str, Any], rating: int = GOOD) -> dict[str, Any]:
    response = await api.post(REVIEWS, answer(card, rating))
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


async def undo(api: Api) -> httpx.Response:
    return await api.post(UNDO, {})


async def batch(api: Api, deck: dict[str, Any], limit: int = 50) -> dict[str, Any]:
    response = await api.get(next_of(deck), limit=limit)
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()
    return result


async def fronts(api: Api, deck: dict[str, Any]) -> list[str]:
    return [card["front"] for card in (await batch(api, deck))["cards"]]


async def a_card(api: Api, deck: dict[str, Any], front: str = "front") -> dict[str, Any]:
    card: dict[str, Any] = (await create(api, deck, basic(front)))["cards"][0]
    return card


async def siblings(api: Api, deck: dict[str, Any], front: str = "one") -> dict[str, Any]:
    body = {"note_type": REVERSED, "fields": {"Anverso": front, "Reverso": f"{front} back"}}
    return await create(api, deck, body)


async def set_options(api: Api, deck: dict[str, Any], **options: object) -> None:
    preset = await api.created(PRESETS, {"name": f"preset {uuid4()}", "options": options})
    changed = await api.patch(f"{DECKS}/{deck['id']}", {"preset_id": preset["id"]})
    assert changed.status_code == 200, changed.text


async def studied(
    api: Api,
    card: dict[str, Any],
    *,
    state: int = 2,
    due: str = "2026-12-25 12:00+00",
    last_review: str = "2026-12-20 12:00+00",
    lapses: int = 0,
    step: int | None = None,
) -> None:
    await api.site.change(
        "UPDATE app.cards SET state = :state, due = cast(:due AS text)::timestamptz, "
        "last_review = cast(:last AS text)::timestamptz, stability = 5, difficulty = 5, "
        "reps = 3, lapses = :lapses, step = :step, interval_days = 5 WHERE id = :id",
        state=state,
        due=due,
        last=last_review,
        lapses=lapses,
        step=step if step is not None else (0 if state in (1, 3) else None),
        id=UUID(card["id"]),
    )


async def stored_card(api: Api, card_id: str) -> tuple[object, ...]:
    [row] = await api.site.rows(CARD.format(card=UUID(card_id)))
    return row


async def logs(api: Api) -> list[tuple[object, ...]]:
    return await api.site.rows(
        "SELECT card_id::text, rating, state_before, undone_at IS NOT NULL, duration_ms, "
        "snapshot_before FROM app.review_logs ORDER BY reviewed_at, id"
    )
