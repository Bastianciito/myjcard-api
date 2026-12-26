import asyncio
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import httpx
import pytest
from app.domain.note_rules import plan_cards
from app.services import notes as note_service
from sqlalchemy import text

from tests.integration.api import DECKS, Api, one_after_the_other, problem, waiting, waits_for
from tests.integration.notes import (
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

NEW_VERSION = "UPDATE app.note_types SET version = version + 1 WHERE name = 'Básica'"


class Held:
    def __init__(self) -> None:
        self.release = threading.Event()
        self.calls = 0

    def __call__(self, *arguments: Any) -> Any:
        self.calls += 1
        assert self.release.wait(timeout=30)
        return plan_cards(*arguments)


@asynccontextmanager
async def held_rendering(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Held]:
    held = Held()
    with monkeypatch.context() as patched:
        patched.setattr(note_service, "plan_cards", held)
        try:
            yield held
        finally:
            held.release.set()


async def rendering(held: Held, task: "asyncio.Task[httpx.Response]", calls: int = 1) -> None:
    async with asyncio.timeout(30):
        while held.calls < calls:
            assert not task.done(), task.result().text
            await asyncio.sleep(0.01)


def connections_in_use(api: Api) -> int:
    in_use: int = api.site.app.state.engine.pool.checkedout()
    return in_use


async def test_ac_wp107_a_note_being_rendered_holds_no_connection_and_no_lock(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))

    async with held_rendering(monkeypatch) as held:
        saved = asyncio.ensure_future(api.post(notes_of(deck), basic("b")))
        await rendering(held, saved)
        while_saving = connections_in_use(api)
        held.release.set()
        assert (await saved).status_code == 201
    async with held_rendering(monkeypatch) as held:
        changed = asyncio.ensure_future(api.patch(note_path(note), {"fields": {"Anverso": "c"}}))
        await rendering(held, changed)
        while_changing = connections_in_use(api)
        async with api.site.app.state.session_factory.begin() as session:
            await session.execute(text("SELECT id FROM app.note_types FOR UPDATE NOWAIT"))
            await session.execute(text("SELECT id FROM app.notes FOR UPDATE NOWAIT"))
        held.release.set()
        assert (await changed).status_code == 200

    assert (while_saving, while_changing) == (0, 0)


async def test_ac_wp107_listing_decks_keeps_answering_while_15_heavy_notes_are_saved(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    many = " ".join(f"{{{{c{number}::w{number}}}}}" for number in range(1, 101))
    long = "**a** " * 2_000

    async with held_rendering(monkeypatch) as held:
        saving = [
            asyncio.ensure_future(api.post(notes_of(deck), cloze(f"n{n} {many} {long}")))
            for n in range(15)
        ]
        await rendering(held, saving[0])
        await asyncio.sleep(1)
        async with asyncio.timeout(5):
            listed = await api.get(DECKS)
        used = connections_in_use(api)
        held.release.set()
        responses = await asyncio.gather(*saving)

    assert (listed.status_code, used) == (200, 0)
    assert [response.status_code for response in responses] == [201] * 15
    assert await stored(api) == (15, 1500)


async def test_ac_wp107_a_type_changed_while_a_note_is_rendered_renders_it_again(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    deck = await api.deck("deck")

    async with held_rendering(monkeypatch) as held:
        saved = asyncio.ensure_future(api.post(notes_of(deck), basic("a")))
        await rendering(held, saved)
        await api.site.change(NEW_VERSION)
        held.release.set()
        response = await saved

    assert (response.status_code, held.calls, await stored(api)) == (201, 2, (1, 1))


async def test_ac_wp107_a_type_that_keeps_changing_gives_a_conflict(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))
    loop = asyncio.get_running_loop()
    calls: list[int] = []

    def changing(*arguments: Any) -> Any:
        calls.append(1)
        asyncio.run_coroutine_threadsafe(api.site.change(NEW_VERSION), loop).result(timeout=10)
        return plan_cards(*arguments)

    monkeypatch.setattr(note_service, "plan_cards", changing)

    saved = await api.post(notes_of(deck), basic("b"))
    changed = await api.patch(note_path(note), {"fields": {"Anverso": "c"}})

    assert problem(saved) == problem(changed) == (409, "conflict")
    assert len(calls) == 6
    assert await stored(api) == (1, 1)


@pytest.mark.parametrize(("version", "status"), [("*", 200), (1, 412)])
async def test_ac_wp107_a_note_changed_while_it_is_rendered_is_read_again(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch, version: int | str, status: int
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))

    async with held_rendering(monkeypatch) as held:
        changed = asyncio.ensure_future(
            api.patch(note_path(note), {"fields": {"Anverso": "b"}}, version=version)
        )
        await rendering(held, changed)
        other = await api.patch(note_path(note), {"tags": ["other"]})
        held.release.set()
        response = await changed

    assert (other.status_code, response.status_code) == (200, status)
    again = await reread(api, note)
    assert again["tags"] == ["other"]
    assert again["fields"]["Anverso"] == ("b" if status == 200 else "a")


async def test_ac_wp107_two_changes_of_one_note_at_once_do_not_both_apply(
    shared_api: Api,
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    note = await create(api, deck, basic("a"))

    responses = await one_after_the_other(
        api,
        "SELECT id FROM app.notes FOR UPDATE",
        api.patch(note_path(note), {"tags": ["x"]}, version=1),
        api.patch(note_path(note), {"tags": ["y"]}, version=1),
    )

    assert sorted(response.status_code for response in responses) == [200, 412]


async def test_ac_wp107_two_changes_of_one_card_at_once_do_not_both_apply(
    shared_api: Api,
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    [card] = (await create(api, deck, basic("a")))["cards"]

    responses = await one_after_the_other(
        api,
        "SELECT id FROM app.cards FOR UPDATE",
        api.patch(card_path(card), {"suspended": True}, version=1),
        api.patch(card_path(card), {"buried": True}, version=1),
    )

    assert sorted(response.status_code for response in responses) == [200, 412]


async def test_ac_wp107_a_moved_card_waits_for_a_lock_of_its_new_deck(shared_api: Api) -> None:
    api = shared_api
    deck, other = await api.deck("deck"), await api.deck("other")
    [card] = (await create(api, deck, basic("a")))["cards"]

    was_waiting, response = await waits_for(
        api,
        "SELECT id FROM app.decks WHERE name = 'other' FOR NO KEY UPDATE",
        api.patch(card_path(card), {"deck_id": other["id"]}),
    )

    assert (was_waiting, response.status_code) == (True, 200)


async def test_ac_wp107_a_note_type_given_by_id_is_read_for_share(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    note_type = await api.note_type("Básica")

    was_waiting, response = await waits_for(
        api,
        "SELECT id FROM app.note_types FOR SHARE",
        api.post(notes_of(deck), basic("a") | {"note_type": note_type["id"]}),
    )

    assert (was_waiting, response.status_code) == (False, 201)


async def test_ac_wp107_a_new_note_and_an_edit_with_its_text_never_deadlock(
    shared_api: Api,
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    answers: set[tuple[int, int]] = set()

    for number in range(80):
        note = await create(api, deck, cloze(f"{{{{c1::old{number}}}}}"))
        text_of_both = f"{{{{c1::a{number}}}}} {{{{c2::b}}}}"
        changed, saved = await asyncio.gather(
            api.patch(note_path(note), {"fields": {"Texto": text_of_both}}),
            api.post(notes_of(deck), cloze(text_of_both)),
        )
        answers.add((changed.status_code, saved.status_code))

    assert answers <= {(200, 409), (409, 201)}


async def test_ac_wp107_a_deadlock_is_a_conflict(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    other = await api.deck("other")
    [card] = (await create(api, deck, basic("a")))["cards"]

    async with api.site.app.state.session_factory() as holder:
        await holder.execute(
            text("SELECT id FROM app.decks WHERE id = :id FOR UPDATE"), {"id": UUID(other["id"])}
        )
        async with asyncio.timeout(30):
            moved = asyncio.ensure_future(api.patch(card_path(card), {"deck_id": other["id"]}))
            while await waiting(api) == 0:
                assert not moved.done(), moved.result().text
            await holder.execute(text("SELECT id FROM app.cards FOR UPDATE"))
        await holder.commit()

    assert problem(await moved) == (409, "conflict")
