import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import pytest
from app.infra.repositories.study import Study
from sqlalchemy.ext.asyncio import AsyncSession

from tests.integration.api import DECKS, Api, problem, statements
from tests.integration.notes import card_path, note_path, reread
from tests.integration.study import (
    AGAIN,
    EASY,
    GOOD,
    HARD,
    REVIEWS,
    a_card,
    answer,
    batch,
    logs,
    review,
    set_options,
    siblings,
    stored_card,
    studied,
)

pytestmark = pytest.mark.anyio


async def test_wp108_review_saves_the_card_and_its_log_with_the_state_before(
    api: Api, log_stream: io.StringIO
) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck, "secret words")
    await studied(api, card)

    result = await review(api, card)

    assert result["card"]["state"] == "review"
    assert result["card"]["version"] == card["version"] + 1
    assert (result["card"]["reps"], result["card"]["lapses"]) == (4, 0)
    assert result["leech"] is False
    assert result["buried_card_ids"] == []
    assert result["counts"] == {"new": 0, "learning": 0, "review": 0}
    [(card_id, rating, state_before, undone, duration, snapshot)] = await logs(api)
    assert (card_id, rating, state_before, undone, duration) == (card["id"], 3, 2, False, 1200)
    assert isinstance(snapshot, dict)
    assert snapshot["due"] == "2026-12-25T12:00:00+00:00"
    assert snapshot["last_review"] == "2026-12-20T12:00:00+00:00"
    assert "review.recorded" in log_stream.getvalue()
    assert "secret words" not in log_stream.getvalue()


@pytest.mark.parametrize(
    ("rating", "state"), [(AGAIN, "learning"), (HARD, "learning"), (EASY, "review")]
)
async def test_wp108_review_of_a_new_card_counts_it_as_answered(
    api: Api, rating: int, state: str
) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, new_per_day=1)
    first = await a_card(api, deck, "first")
    await a_card(api, deck, "second")

    result = await review(api, first, rating)

    assert result["card"]["state"] == state
    assert result["counts"]["new"] == 0


async def test_wp108_review_locks_the_card_for_update(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    card = await a_card(api, deck)

    with statements(api) as sent:
        await review(api, card)

    [locking] = [item for item in sent if "FROM app.cards" in item and "FOR UPDATE" in item]
    assert "ORDER BY app.cards.id" in locking
    assert sent.index(locking) < next(
        number for number, item in enumerate(sent) if item.startswith("UPDATE app.cards")
    )


async def test_wp108_review_that_fails_half_way_changes_nothing(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, bury_new=True, leech_threshold=1)
    note = await siblings(api, deck)
    card, sibling = note["cards"]
    await studied(api, card)
    before = [await stored_card(api, item["id"]) for item in note["cards"]]

    async def broken(*arguments: object) -> None:
        raise ConnectionError

    monkeypatch.setattr(Study, "add_log", broken)

    response = await api.post(REVIEWS, answer(card, AGAIN))

    assert response.status_code == 500
    assert [await stored_card(api, item["id"]) for item in (card, sibling)] == before
    assert (await reread(api, note))["tags"] == []
    assert await logs(api) == []


async def test_wp108_review_repeated_gives_the_first_result_even_days_later(api: Api) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    body = answer(card)
    first = (await api.post(REVIEWS, body)).json()
    after = await stored_card(api, card["id"])

    api.site.clock.advance(minutes=1)
    soon = (await api.post(REVIEWS, body)).json()
    api.site.clock.advance(days=1)
    await api.visitor.login()
    late = await api.post(REVIEWS, body)

    assert soon == first
    assert late.json()["card"] == first["card"]
    assert await stored_card(api, card["id"]) == after
    assert len(await logs(api)) == 1


@pytest.mark.parametrize("change", ["card", "rating"])
async def test_wp108_review_id_of_another_answer_is_a_conflict(api: Api, change: str) -> None:
    deck = await api.deck("deck")
    card, other = await a_card(api, deck, "one"), await a_card(api, deck, "two")
    body = answer(card)
    await api.post(REVIEWS, body)

    again = answer(other if change == "card" else card, GOOD if change == "card" else EASY)
    response = await api.post(REVIEWS, again | {"client_review_id": body["client_review_id"]})

    assert problem(response) == (409, "client_review_id_reused")
    assert len(await logs(api)) == 1


@pytest.mark.parametrize(
    "change", [{"suspended": True}, {"buried": True}, {"reset": True}, {"deck_id": "other"}]
)
async def test_wp108_review_of_a_card_that_changed_since_it_was_read_is_a_conflict(
    api: Api, change: dict[str, Any]
) -> None:
    deck, other = await api.deck("deck"), await api.deck("other")
    card = await a_card(api, deck)
    if "deck_id" in change:
        change = {"deck_id": other["id"]}
    changed = (await api.patch(card_path(card), change)).json()

    response = await api.post(REVIEWS, answer(card))

    assert problem(response) == (409, "card_changed")
    assert changed["version"] > card["version"]
    assert await logs(api) == []


@pytest.mark.parametrize("change", [{"suspended": True}, {"buried": True}])
async def test_wp108_review_of_a_card_set_aside_is_a_conflict_with_its_new_version(
    api: Api, change: dict[str, Any]
) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    changed = (await api.patch(card_path(card), change)).json()

    response = await api.post(REVIEWS, answer(changed))

    assert problem(response) == (409, "card_changed")


async def test_wp108_review_answered_by_another_tab_is_a_conflict(api: Api) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    await review(api, card, AGAIN)

    response = await api.post(REVIEWS, answer(card, GOOD))

    assert problem(response) == (409, "card_changed")
    assert len(await logs(api)) == 1


async def test_wp108_review_of_a_deleted_card_is_not_found(api: Api) -> None:
    deck = await api.deck("deck")
    note = await siblings(api, deck)
    await api.delete(note_path(note))

    response = await api.post(REVIEWS, answer(note["cards"][0]))
    unknown = await api.post(REVIEWS, answer({"id": str(uuid4()), "version": 1}))

    assert problem(response) == problem(unknown) == (404, "card_not_found")


async def test_wp108_review_counts_the_deck_that_is_studied(api: Api) -> None:
    parent = await api.deck("parent")
    child = await api.deck("child", parent)
    card = await a_card(api, child, "one")
    await a_card(api, parent, "two")

    result = (await api.post(REVIEWS, answer(card, deck_id=parent["id"]))).json()

    assert result["counts"] == {"new": 1, "learning": 1, "review": 0}
    assert result["counts"] == (await api.get(f"{DECKS}/{parent['id']}/stats")).json()


async def test_wp108_review_with_an_unknown_studied_deck_changes_nothing(api: Api) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)

    response = await api.post(REVIEWS, answer(card, deck_id=str(uuid4())))

    assert problem(response) == (404, "deck_not_found")
    assert await logs(api) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rating", 0),
        ("rating", 5),
        ("duration_ms", -1),
        ("duration_ms", 86_400_001),
        ("card_version", None),
        ("card_version", 2**31),
        ("client_review_id", "one"),
        ("extra", 1),
    ],
)
async def test_wp108_review_refuses_a_body_out_of_range(
    api: Api, field: str, value: object
) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    body = answer(card) | {field: value}

    assert problem(await api.post(REVIEWS, body)) == (422, "validation_error")


async def test_wp108_review_needs_the_csrf_token(api: Api) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)

    response = await api.visitor.http.post(
        REVIEWS, json=answer(card), headers={"Origin": "https://localhost:3000"}
    )

    assert problem(response) == (403, "csrf_invalid")


@pytest.mark.parametrize(
    ("option", "kind", "buried"),
    [
        ("bury_new", "new", True),
        ("bury_review", "new", False),
        ("bury_review", "review", True),
        ("bury_new", "review", False),
        ("bury_interday", "interday", True),
        ("bury_review", "interday", False),
    ],
)
async def test_wp108_review_buries_the_siblings_that_the_preset_says(
    api: Api,
    option: str,
    kind: str,
    buried: bool,  # noqa: FBT001
) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, **{option: True})
    note = await siblings(api, deck)
    card, sibling = note["cards"]
    if kind == "review":
        await studied(api, sibling)
    if kind == "interday":
        await studied(api, sibling, state=1, last_review="2026-12-23 12:00+00")

    result = await review(api, card)

    stored = await stored_card(api, sibling["id"])
    assert result["buried_card_ids"] == ([sibling["id"]] if buried else [])
    assert (str(stored[11]) == "2026-12-26") is buried
    assert stored[13] == sibling["version"] + buried
    shown = [item["card_id"] for item in (await batch(api, deck))["cards"]]
    assert (sibling["id"] in shown) is not buried


@pytest.mark.parametrize(("action", "suspended"), [("tag_only", False), ("suspend", True)])
async def test_wp108_review_marks_a_leech_at_the_threshold(
    api: Api,
    action: str,
    suspended: bool,  # noqa: FBT001
) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, leech_action=action)
    note = await siblings(api, deck)
    card = note["cards"][0]
    await studied(api, card, lapses=7)

    result = await review(api, card, AGAIN)
    after = await reread(api, note)

    assert result["leech"] is True
    assert result["card"]["lapses"] == 8
    assert result["card"]["suspended"] is suspended
    assert after["tags"] == ["leech"]
    assert after["version"] == note["version"] + 1


async def test_wp108_review_warns_of_a_tagged_leech_again_without_touching_the_note(
    api: Api,
) -> None:
    deck = await api.deck("deck")
    note = await siblings(api, deck)
    card = note["cards"][0]
    await api.patch(note_path(note), {"tags": ["leech"]})
    await studied(api, card, lapses=11)

    result = await review(api, card, AGAIN)

    assert result["leech"] is True
    assert (await reread(api, note))["version"] == note["version"] + 1


async def test_wp108_review_between_warnings_is_not_a_leech(api: Api) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    await studied(api, card, lapses=8)

    assert (await review(api, card, AGAIN))["leech"] is False


async def test_wp108_review_uses_the_steps_of_the_preset(api: Api) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, learning_steps=[120, 3600])
    card = await a_card(api, deck)

    result = await review(api, card, GOOD)

    assert result["card"]["due"] == "2026-12-25T13:00:00Z"


async def test_wp108_study_returns_current_burial_on_replay(api: Api) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    assert (await batch(api, deck))["cards"][0]["buried"] is False
    body = answer(card)
    first = (await api.post(REVIEWS, body)).json()
    assert first["card"]["buried"] is False
    await api.patch(card_path(card), {"buried": True})
    replay = (await api.post(REVIEWS, body)).json()
    assert replay["card"] == first["card"] | {"buried": True}


async def test_wp108_replay_uses_the_current_deck_after_move_and_deletion(api: Api) -> None:
    original, current = await api.deck("old"), await api.deck("new")
    card = await a_card(api, original)
    body = answer(card, EASY)
    first = (await api.post(REVIEWS, body)).json()
    moved = await api.patch(card_path(card), {"deck_id": current["id"]})
    assert moved.status_code == 200
    assert (await api.delete(f"{DECKS}/{original['id']}")).status_code == 204
    await a_card(api, current, "remaining")
    replay = (await api.post(REVIEWS, body)).json()
    assert replay["card"] == first["card"]
    assert replay["counts"]["new"] == 1
    assert len(await logs(api)) == 1


@pytest.mark.parametrize("field", ["card_version", "rating", "duration_ms"])
@pytest.mark.parametrize("value", [True, False, 1.0, "1"])
async def test_wp108_review_requires_json_integers(api: Api, field: str, value: object) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    response = await api.post(REVIEWS, answer(card) | {field: value})
    assert problem(response) == (422, "validation_error")
    assert await logs(api) == []


async def test_wp108_recorded_event_requires_commit_and_excludes_replay(
    api: Api, log_stream: io.StringIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    body = answer(card)
    begin = api.site.app.state.session_factory.begin

    @asynccontextmanager
    async def fail_commit() -> AsyncIterator[AsyncSession]:
        async with begin() as session:
            yield session
            raise ConnectionError

    with monkeypatch.context() as patch:
        patch.setattr(api.site.app.state.session_factory, "begin", fail_commit)
        assert (await api.post(REVIEWS, body)).status_code == 500
    assert await logs(api) == []
    assert "review.recorded" not in log_stream.getvalue()
    for _ in range(2):
        assert (await api.post(REVIEWS, body)).status_code == 200
    assert log_stream.getvalue().count("review.recorded") == 1
