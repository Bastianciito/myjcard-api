import asyncio
import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from app.domain import study as study_rules
from app.domain.queue import build_queue
from app.domain.scheduling import CardSchedState, CardState, FsrsScheduler, PresetConfig, Rating
from app.infra.repositories.study import Study
from app.services import study as study_service

from tests.integration.api import DECKS, NOTE_TYPES, Api, problem
from tests.integration.notes import card_path, create, note_path
from tests.integration.study import (
    AGAIN,
    REVIEWS,
    a_card,
    answer,
    batch,
    fronts,
    next_of,
    review,
    set_options,
    studied,
)

pytestmark = pytest.mark.anyio


async def test_wp108_next_orders_learning_reviews_new_and_learning_ahead(api: Api) -> None:
    deck = await api.deck("deck")
    ahead, new, due, learning, later = [
        await a_card(api, deck, name) for name in ("ahead", "new", "due", "learning", "later")
    ]
    await studied(api, ahead, state=1, due="2026-12-25 12:19+00", last_review="2026-12-25 11:59+00")
    await studied(
        api, learning, state=3, due="2026-12-25 11:59+00", last_review="2026-12-25 11:49+00"
    )
    await studied(api, later, state=1, due="2026-12-25 12:21+00", last_review="2026-12-25 12:00+00")
    await studied(api, due)

    found = await batch(api, deck)

    assert [card["front"] for card in found["cards"]] == ["learning", "due", "new", "ahead"]
    assert found["counts"] == {"new": 1, "learning": 2, "review": 1}
    assert [card["state"] for card in found["cards"]] == [
        "relearning",
        "review",
        "new",
        "learning",
    ]
    assert found["counts"] == (await api.get(f"{DECKS}/{deck['id']}/stats")).json()
    assert new["id"] == found["cards"][2]["card_id"]


async def test_wp108_next_leaves_out_suspended_and_buried_cards(api: Api) -> None:
    deck = await api.deck("deck")
    cards = [await a_card(api, deck, name) for name in ("suspended", "buried", "shown")]
    await api.patch(card_path(cards[0]), {"suspended": True})
    await api.patch(card_path(cards[1]), {"buried": True})

    assert await fronts(api, deck) == ["shown"]


async def test_wp108_next_takes_reviews_of_today_that_were_not_answered_today(api: Api) -> None:
    deck = await api.deck("deck")
    today, tomorrow, answered = [
        await a_card(api, deck, name) for name in ("today", "tomorrow", "answered")
    ]
    await studied(api, today, due="2026-12-26 06:59+00")
    await studied(api, tomorrow, due="2026-12-26 07:00+00")
    await studied(api, answered, last_review="2026-12-25 07:00+00")

    assert await fronts(api, deck) == ["today"]


@pytest.mark.parametrize(
    ("mix", "expected"),
    [
        ("mix", ["r1", "n1", "r2", "n2"]),
        ("reviews_first", ["r1", "r2", "n1", "n2"]),
        ("new_first", ["n1", "n2", "r1", "r2"]),
    ],
)
async def test_wp108_next_mixes_as_the_preset_of_the_studied_deck_says(
    api: Api, mix: str, expected: list[str]
) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, new_review_mix=mix)
    for name in ("r1", "r2"):
        await studied(api, await a_card(api, deck, name))
    for name in ("n1", "n2"):
        await a_card(api, deck, name)

    assert await fronts(api, deck) == expected


async def test_wp108_next_keeps_the_limits_of_each_deck_under_its_parents(api: Api) -> None:
    parent = await api.deck("parent")
    child = await api.deck("child", parent)
    other = await api.deck("other", parent)
    await set_options(api, parent, new_per_day=3, reviews_per_day=1)
    await set_options(api, child, new_per_day=1)
    await set_options(api, other, new_per_day=10)
    for deck in (child, other):
        for number in range(4):
            await a_card(api, deck, f"{deck['name']} {number}")
        await studied(api, await a_card(api, deck, f"{deck['name']} review"))

    found = await batch(api, parent)

    names = [card["front"] for card in found["cards"]]
    assert found["counts"] == {"new": 3, "learning": 0, "review": 1}
    assert len([name for name in names if name.endswith("review")]) == 1
    assert len([name for name in names if name.startswith("child")]) <= 2
    assert len(names) == 4
    assert (await batch(api, child))["counts"]["new"] == 1


async def test_wp108_next_cuts_the_batch_and_not_the_queue(api: Api) -> None:
    deck = await api.deck("deck")
    for name in ("r1", "r2", "r3", "r4"):
        await studied(api, await a_card(api, deck, name))
    for name in ("n1", "n2"):
        await a_card(api, deck, name)

    whole = await fronts(api, deck)
    first = await batch(api, deck, limit=3)

    assert [card["front"] for card in first["cards"]] == whole[:3]
    assert first["counts"] == {"new": 2, "learning": 0, "review": 4}


async def test_wp108_next_takes_20_cards_unless_asked_and_at_most_50(api: Api) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, new_per_day=100)
    for number in range(52):
        await a_card(api, deck, f"card {number}")

    unasked = (await api.get(next_of(deck))).json()

    assert len(unasked["cards"]) == 20
    assert len((await batch(api, deck, limit=50))["cards"]) == 50
    for limit in (0, 51):
        assert problem(await api.get(next_of(deck), limit=limit)) == (422, "validation_error")


async def test_wp108_next_ends_the_batch_before_it_grows_too_large(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    deck = await api.deck("deck")
    for number in range(12):
        await a_card(api, deck, f"card {number}")
    [first] = (await batch(api, deck, limit=1))["cards"]
    size = len(first["front"]) + len(first["back"]) + len(first["css"])

    monkeypatch.setattr(study_rules, "MAX_BATCH_CHARS", size * 7 + size // 2)
    some = (await batch(api, deck))["cards"]
    monkeypatch.setattr(study_rules, "MAX_BATCH_CHARS", 1)
    one = (await batch(api, deck))["cards"]

    assert len(some) == 7
    assert [card["card_id"] for card in one] == [first["card_id"]]


async def test_wp108_next_renders_both_sides_with_css_and_audio(api: Api) -> None:
    deck = await api.deck("deck")
    media = "0193f6d0-0000-7000-8000-000000000001"
    hidden = "0193f6d0-0000-7000-8000-000000000002"
    note_type = await api.created(
        NOTE_TYPES,
        {
            "name": "Sounds",
            "css": ".card { color: red }",
            "fields": [{"name": "F"}, {"name": "B"}, {"name": "H"}],
            "templates": [
                {"name": "one", "front": "{{F}}", "back": "{{FrontSide}} {{B}} {{hint:H}}"}
            ],
        },
    )
    fields = {
        "F": f"**a** <b> [audio](media:{media})",
        "B": "back",
        "H": f"[audio](media:{hidden})",
    }
    await create(api, deck, {"note_type": note_type["id"], "fields": fields})

    [card] = (await batch(api, deck))["cards"]

    assert "<strong>a</strong> &lt;b&gt;" in card["front"]
    assert "back" in card["back"]
    assert "<details" in card["back"]
    assert card["css"] == ".card { color: red }"
    assert card["audio_front"] == [{"media_id": media, "hint": None}]
    assert card["audio_back"] == [{"media_id": hidden, "hint": 1}]
    assert card["autoplay_audio"] is True


async def test_wp108_next_renders_each_cloze_and_says_if_audio_plays_alone(api: Api) -> None:
    deck = await api.deck("deck")
    await set_options(api, deck, autoplay_audio=False)
    body = {"note_type": "Cloze", "fields": {"Texto": "{{c1::uno}} {{c2::dos}}", "Extra": ""}}
    await create(api, deck, body)

    cards = (await batch(api, deck))["cards"]

    assert ["uno" in card["front"] for card in cards] == [False, True]
    assert ["dos" in card["front"] for card in cards] == [True, False]
    assert {card["autoplay_audio"] for card in cards} == {False}


async def test_wp108_next_shows_the_interval_that_each_answer_applies(api: Api) -> None:
    deck = await api.deck("deck")
    for number in range(6):
        await studied(api, await a_card(api, deck, f"card {number}"))
    await api.site.change("UPDATE app.cards SET stability = 200")

    def expected(card_id: str) -> dict[str, int]:
        state = CardSchedState(
            fuzz_seed=UUID(card_id).int,
            state=CardState.REVIEW,
            stability=200,
            difficulty=5,
            reps=3,
            interval_days=5,
            last_review=datetime.fromisoformat("2026-12-20T12:00:00+00:00"),
        )
        preview = FsrsScheduler().preview(state, api.site.clock(), PresetConfig())
        return {rating.name.lower(): int(preview[rating].total_seconds()) for rating in Rating}

    shown = (await batch(api, deck))["cards"]
    done = await review(api, shown[0] | {"id": shown[0]["card_id"]})

    assert len(shown) == 6
    assert [card["intervals"] for card in shown] == [expected(card["card_id"]) for card in shown]
    assert len({card["intervals"]["good"] for card in shown}) > 1
    due = datetime.fromisoformat(done["card"]["due"])
    assert due - api.site.clock() == timedelta(seconds=shown[0]["intervals"]["good"])


async def test_wp108_next_brings_back_a_card_answered_again_after_its_step(api: Api) -> None:
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    await api.post(REVIEWS, answer(card, AGAIN))

    found = await batch(api, deck)

    assert [item["card_id"] for item in found["cards"]] == [card["id"]]
    assert found["counts"] == {"new": 0, "learning": 1, "review": 0}


async def test_wp108_next_of_an_unknown_deck_is_not_found(api: Api) -> None:
    unknown: dict[str, Any] = {"id": "0193f6d0-0000-7000-8000-000000000009"}

    assert problem(await api.get(next_of(unknown))) == (404, "deck_not_found")


async def test_wp108_next_of_an_empty_deck_has_no_cards(api: Api) -> None:
    deck = await api.deck("deck")

    assert await batch(api, deck) == {
        "cards": [],
        "counts": {"new": 0, "learning": 0, "review": 0},
    }


async def test_wp108_next_renders_off_the_event_loop_without_a_connection(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    for number in range(7):
        await a_card(api, deck, f"card {number}")
    seen: list[tuple[bool, int]] = []
    shown = study_service._shown

    def watched(*arguments: Any) -> Any:
        on_the_loop = threading.current_thread() is threading.main_thread()
        seen.append((on_the_loop, api.site.app.state.engine.pool.checkedout()))
        return shown(*arguments)

    monkeypatch.setattr(study_service, "_shown", watched)

    async with asyncio.timeout(30):
        assert len(await fronts(api, deck)) == 7

    assert seen == [(False, 0)] * 7


async def test_wp108_selection_loses_a_card_answered_before_render(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    read = Study.cards_to_show

    async def after_answer(*args: Any) -> Any:
        await review(api, card, Rating.EASY.value)
        return await read(*args)

    monkeypatch.setattr(Study, "cards_to_show", after_answer)
    assert (await batch(api, deck))["cards"] == []
    assert len(await api.site.rows("SELECT id FROM app.review_logs")) == 1


@pytest.mark.parametrize("between_chunks", [True, False])
async def test_wp108_selection_uses_matching_template_and_fields(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch, *, between_chunks: bool
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    short, long = "{{A}}", "{{A}}" * 51
    kind = await api.created(
        NOTE_TYPES,
        {
            "name": "Growing",
            "fields": [{"name": "A"}],
            "templates": [
                {"name": "one", "front": long if between_chunks else short, "back": "ok"}
            ],
        },
    )

    async def add(value: str) -> dict[str, Any]:
        return await create(api, deck, {"note_type": kind["id"], "fields": {"A": value}})

    if between_chunks:
        for i in range(5):
            await add(str(i))
    huge = "x" * 20_000
    last = await add("last" if between_chunks else huge)
    read = Study.cards_to_show
    chunks = 0

    async def update(value: str) -> None:
        response = await api.patch(note_path(last), {"fields": {"A": value}})
        assert response.status_code == 200, response.text

    async def change_template(*args: Any) -> Any:
        nonlocal chunks
        chunks += 1
        if between_chunks and chunks == 1:
            return await read(*args)
        if not between_chunks:
            rows = await read(*args)
            await update("small")
        template = kind["templates"][0] | {"front": short if between_chunks else long}
        changed = await api.patch(f"{NOTE_TYPES}/{kind['id']}", {"templates": [template]})
        assert changed.status_code == 200, changed.text
        if between_chunks:
            await update(huge)
            return await read(*args)
        return rows

    monkeypatch.setattr(Study, "cards_to_show", change_template)
    async with asyncio.timeout(30):
        shown = await fronts(api, deck)
    if between_chunks:
        assert shown == [str(i) * 51 for i in range(5)] + [huge]
    else:
        assert chunks == 1
        assert shown == []


async def test_wp108_selection_keeps_all_learning_candidates_with_limit_one(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    deck = await api.deck("deck")
    for i in range(30):
        card = await a_card(api, deck, str(i))
        await studied(api, card, state=1, last_review="2026-12-25 11:59+00")
    seen: list[int] = []
    build = build_queue

    def capture(*args: Any, **kwargs: Any) -> Any:
        queue = build(*args, **kwargs)
        seen.append(queue.learning_count)
        return queue

    monkeypatch.setattr(study_service, "build_queue", capture)
    result = await batch(api, deck, limit=1)
    assert seen == [30]
    assert result["counts"]["learning"] == 30
    assert len(result["cards"]) == 1


async def test_wp108_selection_counts_a_reset_between_blocks_only_once(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    card = await a_card(api, deck)
    await studied(api, card, state=1, last_review="2026-12-25 11:59+00")
    read = Study.learning

    async def reset_after_read(*args: Any) -> Any:
        rows = await read(*args)
        assert len(rows) == 1
        reset = await api.patch(card_path(card), {"reset": True})
        assert reset.status_code == 200
        return rows

    monkeypatch.setattr(Study, "learning", reset_after_read)
    result = await batch(api, deck)
    assert result["counts"] == {"learning": 0, "new": 1, "review": 0}
    assert [item["state"] for item in result["cards"]] == ["new"]
