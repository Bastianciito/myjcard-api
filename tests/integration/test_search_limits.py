import asyncio
import io
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from app.services import search_turns
from sqlalchemy import event, text

from tests.integration.accounts import LOGIN, ORIGIN, PLANTED, USERNAME
from tests.integration.api import DECKS, Api, problem, waiting
from tests.integration.notes import NOTES, basic, create

pytestmark = pytest.mark.anyio

COSTLY = " ".join(f"-w{number}" for number in range(19))
LARGE_NOTES = (
    "INSERT INTO app.notes (user_id, note_type_id, allow_duplicates, fields, sort_field, "
    "checksum) SELECT t.user_id, t.id, false, jsonb_build_object('f', repeat('![a', 3000)), "
    "repeat(md5(n::text), 625), sha256(convert_to(n::text, 'UTF8')) "
    "FROM app.note_types t, generate_series(1, :count) n WHERE t.name = 'Básica'"
)
HELD = "LOCK TABLE app.notes IN ACCESS EXCLUSIVE MODE"


def in_use(api: Api) -> int:
    used: int = api.site.app.state.engine.pool.checkedout()
    return used


@asynccontextmanager
async def notes_that_cannot_be_read(api: Api) -> AsyncIterator[None]:
    async with api.site.app.state.session_factory() as holder:
        await holder.execute(text(HELD))
        try:
            yield
        finally:
            await holder.rollback()


async def running(api: Api, count: int) -> None:
    async with asyncio.timeout(30):
        while await waiting(api) < count:  # noqa: ASYNC110
            await asyncio.sleep(0.01)


def search(api: Api, query: str = "a") -> "asyncio.Task[httpx.Response]":
    return asyncio.ensure_future(api.get(NOTES, q=query))


async def test_ac_wp107_a_search_over_its_time_is_cancelled_by_postgresql(
    shared_api: Api, log_stream: io.StringIO
) -> None:
    api = shared_api
    async with notes_that_cannot_be_read(api):
        before = time.monotonic()
        response = await api.get(NOTES, q="planted-words")
        taken = time.monotonic() - before
        still_waiting = await waiting(api)

    assert problem(response) == (422, "search_too_slow")
    assert 2.5 < taken < 4.5
    assert still_waiting == 0
    assert "planted-words" not in response.text + log_stream.getvalue()


async def test_ac_wp107_the_time_of_a_search_covers_all_its_queries(
    shared_api: Api,
) -> None:
    api = shared_api
    engine = api.site.app.state.engine.sync_engine
    deck_queries: list[str] = []

    def delay(*arguments: Any) -> None:
        statement = str(arguments[2])
        if "app.decks" in statement and "SELECT" in statement:
            deck_queries.append(statement)
            time.sleep(0.4)

    event.listen(engine, "before_cursor_execute", delay)
    try:
        response = await api.get(NOTES, q=" ".join(f"deck:d{number}" for number in range(12)))
    finally:
        event.remove(engine, "before_cursor_execute", delay)

    assert problem(response) == (422, "search_too_slow")
    assert len(deck_queries) < 12


async def test_ac_wp107_two_searches_run_at_once_and_the_third_waits_without_a_connection(
    shared_api: Api,
) -> None:
    api = shared_api
    async with notes_that_cannot_be_read(api):
        searches = [search(api) for _ in range(2)]
        await running(api, 2)
        third = search(api)
        await asyncio.sleep(0.5)
        held, blocked = in_use(api), await waiting(api)
        decks = await api.get(DECKS)
    responses = await asyncio.gather(*searches, third)

    assert (held, blocked, decks.status_code) == (3, 2, 200)
    assert [response.status_code for response in responses] == [200, 200, 200]


async def test_ac_wp107_a_search_that_waits_too_long_for_its_turn_is_a_conflict(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    async with notes_that_cannot_be_read(api):
        searches = [search(api) for _ in range(2)]
        await running(api, 2)
        monkeypatch.setattr(search_turns, "TURN_WAIT_SECONDS", 0.2)
        third = await api.get(NOTES, q="a")
    await asyncio.gather(*searches)

    assert problem(third) == (409, "conflict")
    assert (await api.get(NOTES)).status_code == 200


async def test_ac_wp107_a_search_that_failed_or_ran_out_of_time_frees_its_place(
    shared_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = shared_api
    monkeypatch.setattr(search_turns, "SEARCH_SECONDS", 0.2)
    async with notes_that_cannot_be_read(api):
        late = await asyncio.gather(*(search(api) for _ in range(2)))

    async def broken(*arguments: object, **options: object) -> None:
        raise ConnectionError

    with monkeypatch.context() as patched:
        patched.setattr("app.services.notes.Notes.matching", broken)
        failed = [await api.get(NOTES) for _ in range(3)]
    monkeypatch.undo()

    assert [response.status_code for response in late] == [422, 422]
    assert [response.status_code for response in failed] == [500, 500, 500]
    assert [(await api.get(NOTES)).status_code for _ in range(3)] == [200, 200, 200]
    assert in_use(api) == 0


async def test_ac_wp107_a_client_that_leaves_frees_its_place(shared_api: Api) -> None:
    api = shared_api
    async with notes_that_cannot_be_read(api):
        searches = [search(api) for _ in range(3)]
        await running(api, 2)
        for task in searches:
            task.cancel()
        await asyncio.gather(*searches, return_exceptions=True)
        async with asyncio.timeout(2):
            while await waiting(api) or in_use(api) > 1:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
    async with asyncio.timeout(2):
        responses = await asyncio.gather(*(search(api) for _ in range(2)))

    assert [response.status_code for response in responses] == [200, 200]
    assert in_use(api) == 0


async def test_ac_wp107_decks_and_login_answer_during_80_searches_over_large_notes(
    shared_api: Api,
) -> None:
    api = shared_api
    deck = await api.deck("deck")
    await create(api, deck, basic("one"))
    await api.site.change(LARGE_NOTES, count=2_000)

    searches = [search(api, COSTLY) for _ in range(80)]
    answered: list[float] = []
    async with api.site.visitor("192.0.2.99") as visitor:
        for _ in range(3):
            await asyncio.sleep(0.3)
            before = time.monotonic()
            decks = await api.get(DECKS)
            login = await visitor.http.post(
                LOGIN, json={"username": USERNAME, "password": PLANTED}, headers=ORIGIN
            )
            answered.append(time.monotonic() - before)
            assert (decks.status_code, login.status_code) == (200, 200)
    statuses = {response.status_code for response in await asyncio.gather(*searches)}

    assert statuses <= {200, 409, 422}
    assert max(answered) < 5
    assert (await api.get(NOTES, q="one")).status_code == 200
    assert in_use(api) == 0
