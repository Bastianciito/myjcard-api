import asyncio
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx
import pytest
from app.domain.note_type_rules import check_existing_cards
from app.services import note_types

from tests.integration.api import NOTE_TYPES, Api, problem
from tests.integration.notes import create, note_path

pytestmark = pytest.mark.anyio

MANY = 40_000
INSERT_NOTES = (
    "INSERT INTO app.notes (user_id, note_type_id, allow_duplicates, fields, sort_field, "
    "checksum) SELECT t.user_id, t.id, false, jsonb_build_object(f.id::text, 'f' || n, "
    "b.id::text, 'b' || n), 'f' || n, sha256(convert_to('f' || n, 'UTF8')) "
    "FROM app.note_types t "
    "JOIN app.note_type_fields f ON f.note_type_id = t.id AND f.ord = 0 "
    "JOIN app.note_type_fields b ON b.note_type_id = t.id AND b.ord = 1, "
    "generate_series(1, :count) n WHERE t.name = 'Mine'"
)
INSERT_CARDS = (
    "INSERT INTO app.cards (note_id, deck_id, template_id, new_position) "
    "SELECT n.id, d.id, p.id, 1 FROM app.notes n "
    "JOIN app.note_type_templates p ON p.note_type_id = n.note_type_id, app.decks d "
    "WHERE d.name = 'deck'"
)
SIMPLE: dict[str, Any] = {
    "name": "Mine",
    "fields": [{"name": "Front"}, {"name": "Back"}],
    "templates": [{"name": "Card", "front": "{{Front}}", "back": "{{Back}}"}],
}


@dataclass
class Studied:
    api: Api
    deck: dict[str, Any]
    note_type: dict[str, Any]

    @property
    def path(self) -> str:
        return f"{NOTE_TYPES}/{self.note_type['id']}"

    def change(self, front: str = "{{Back}}", **changes: str) -> dict[str, Any]:
        [template] = self.note_type["templates"]
        return {"templates": [template | {"front": front} | changes]}

    async def note(self, front: str, back: str) -> dict[str, Any]:
        body = {"note_type": "Mine", "fields": {"Front": front, "Back": back}}
        return await create(self.api, self.deck, body)

    async def stored(self) -> tuple[str, int]:
        body = (await self.api.get(self.path)).json()
        return body["templates"][0]["front"], body["version"]

    def patch(
        self, body: dict[str, Any], version: int | str = "*"
    ) -> "asyncio.Task[httpx.Response]":
        return asyncio.ensure_future(self.api.patch(self.path, body, version=version))


@pytest.fixture
async def studied(shared_api: Api) -> Studied:
    deck = await shared_api.deck("deck")
    note_type = await shared_api.created(NOTE_TYPES, SIMPLE)
    return Studied(shared_api, deck, note_type)


@dataclass
class Pause:
    started: threading.Event = field(default_factory=threading.Event)
    finish: threading.Event = field(default_factory=threading.Event)
    calls: list[int] = field(default_factory=list)

    def __call__(self, *arguments: Any) -> None:
        self.calls.append(len(self.calls))
        if len(self.calls) == 1:
            self.started.set()
            assert self.finish.wait(timeout=120)
        check_existing_cards(*arguments)

    async def result(self, task: "asyncio.Task[httpx.Response]") -> httpx.Response:
        self.finish.set()
        return await task

    async def reached(self, task: "asyncio.Task[httpx.Response]") -> None:
        async with asyncio.timeout(30):
            while not self.started.is_set():
                assert not task.done(), task.result().text
                await asyncio.sleep(0.01)


@asynccontextmanager
async def paused(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Pause]:
    pause = Pause()
    with monkeypatch.context() as patched:
        patched.setattr(note_types, "check_existing_cards", pause)
        try:
            yield pause
        finally:
            pause.finish.set()


async def test_ac_wp107_other_requests_keep_working_while_40000_notes_are_checked(
    studied: Studied, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = studied.api
    on_the_loop: list[bool] = []

    def watched(*arguments: Any) -> None:
        on_the_loop.append(threading.current_thread() is threading.main_thread())
        check_existing_cards(*arguments)

    monkeypatch.setattr(note_types, "check_existing_cards", watched)
    await api.site.change(INSERT_NOTES, count=MANY)
    await api.site.change(INSERT_CARDS)
    change = studied.patch(studied.change())
    answered: list[float] = []
    saved = 0
    while not change.done():
        before = time.monotonic()
        note = await studied.note(f"new {saved}", "has a back")
        edit = await api.patch(note_path(note), {"tags": ["x"]})
        listed = await api.get("/api/v1/notes", q=f'"new {saved}"')
        assert (edit.status_code, listed.status_code) == (200, 200)
        if not change.done():
            answered.append(time.monotonic() - before)
            saved += 1

    response = await change
    assert response.status_code == 200, response.text
    assert saved >= 3
    assert max(answered) < 30
    assert set(on_the_loop) == {False}
    assert await studied.stored() == ("{{Back}}", 2)


async def test_ac_wp107_a_note_added_meanwhile_is_checked(
    studied: Studied, monkeypatch: pytest.MonkeyPatch
) -> None:
    await studied.note("a", "b")
    async with paused(monkeypatch) as pause:
        change = studied.patch(studied.change())
        await pause.reached(change)
        await studied.note("only a front", "")
        response = await pause.result(change)

    assert problem(response) == (422, "template_empties_card")
    assert len(pause.calls) == 2
    assert await studied.stored() == ("{{Front}}", 1)


async def test_ac_wp107_a_note_changed_meanwhile_is_checked_and_only_it(
    studied: Studied, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await studied.note("a", "b")
    await studied.note("c", "d")
    seen: list[int] = []

    real = check_existing_cards

    def counted(*arguments: Any) -> None:
        samples = list(arguments[2])
        seen.append(len(samples))
        real(arguments[0], arguments[1], samples, arguments[3])

    async with paused(monkeypatch) as pause:
        monkeypatch.setitem(globals(), "check_existing_cards", counted)
        change = studied.patch(studied.change())
        await pause.reached(change)
        edited = await studied.api.patch(note_path(first), {"fields": {"Back": ""}})
        assert edited.status_code == 200
        response = await pause.result(change)

    assert problem(response) == (422, "template_empties_card")
    assert seen == [2, 1]
    assert await studied.stored() == ("{{Front}}", 1)


async def test_ac_wp107_a_note_deleted_meanwhile_does_not_stop_the_change(
    studied: Studied, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = await studied.note("a", "")
    await studied.note("c", "d")
    monkeypatch.setattr(note_types, "NOTES_PER_BATCH", 1)
    async with paused(monkeypatch) as pause:
        change = studied.patch(studied.change("{{Front}}{{Back}}"))
        await pause.reached(change)
        assert (await studied.api.delete(note_path(note))).status_code == 204

    assert (await change).status_code == 200


async def test_ac_wp107_a_type_that_gets_its_first_note_meanwhile_is_checked(
    studied: Studied, monkeypatch: pytest.MonkeyPatch
) -> None:
    check_needed = note_types.NoteTypeService._check_needed

    async def then_a_note(*arguments: Any) -> Any:
        found = await check_needed(*arguments)
        await studied.note("only a front", "")
        return found

    monkeypatch.setattr(note_types.NoteTypeService, "_check_needed", then_a_note)

    response = await studied.api.patch(studied.path, studied.change())

    assert problem(response) == (422, "template_empties_card")


@pytest.mark.parametrize(("elapsed", "status"), [(59.9, 200), (60.1, 422)], ids=["under", "over"])
async def test_ac_wp107_the_check_takes_at_most_60_seconds_and_else_changes_nothing(
    studied: Studied, monkeypatch: pytest.MonkeyPatch, elapsed: float, status: int
) -> None:
    await studied.note("a", "b")
    now = [1000.0]
    monkeypatch.setattr(note_types, "monotonic", lambda: now[0])

    def slow(*arguments: Any) -> None:
        now[0] = 1000.0 + elapsed
        check_existing_cards(*arguments)

    monkeypatch.setattr(note_types, "check_existing_cards", slow)

    response = await studied.api.patch(
        studied.path, studied.change() | {"name": "Renamed", "css": "p {}"}
    )

    assert response.status_code == status, response.text
    stored = (await studied.api.get(studied.path)).json()
    if status == 422:
        assert response.json()["code"] == "note_type_too_large"
        assert (stored["name"], stored["css"], stored["version"]) == ("Mine", "", 1)
        assert stored["templates"] == studied.note_type["templates"]
    else:
        assert stored["version"] == 2


async def test_ac_wp107_the_time_limit_also_covers_what_is_checked_at_the_end(
    studied: Studied, monkeypatch: pytest.MonkeyPatch
) -> None:
    await studied.note("a", "b")
    now = [0.0]
    monkeypatch.setattr(note_types, "monotonic", lambda: now[0])
    async with paused(monkeypatch) as pause:
        change = studied.patch(studied.change())
        await pause.reached(change)
        await studied.note("c", "d")
        now[0] = 61.0
        response = await pause.result(change)

    assert problem(response) == (422, "note_type_too_large")
    assert await studied.stored() == ("{{Front}}", 1)


async def test_ac_wp107_a_user_runs_one_check_at_a_time(
    studied: Studied, monkeypatch: pytest.MonkeyPatch
) -> None:
    await studied.note("a", "b")
    async with paused(monkeypatch) as pause:
        first = studied.patch(studied.change())
        await pause.reached(first)
        second = await studied.api.patch(studied.path, studied.change("{{Front}}!"))
        styled = await studied.api.patch(studied.path, {"css": "p {}"})

    assert problem(second) == (409, "conflict")
    assert styled.status_code == 200
    assert (await first).status_code == 200
    third = await studied.api.patch(studied.path, studied.change("{{Front}}!"))
    assert third.status_code == 200


async def test_ac_wp107_a_check_that_fails_leaves_room_for_the_next(studied: Studied) -> None:
    await studied.note("a", "")

    refused = await studied.api.patch(studied.path, studied.change())
    accepted = await studied.api.patch(studied.path, studied.change("{{Front}}!"))

    assert problem(refused) == (422, "template_empties_card")
    assert accepted.status_code == 200


@pytest.mark.parametrize(("version", "code"), [(1, "precondition_failed"), ("*", "conflict")])
async def test_ac_wp107_a_type_changed_during_its_check_is_not_overwritten(
    studied: Studied, monkeypatch: pytest.MonkeyPatch, version: int | str, code: str
) -> None:
    await studied.note("a", "b")
    async with paused(monkeypatch) as pause:
        change = studied.patch(studied.change(), version)
        await pause.reached(change)
        renamed = await studied.api.patch(studied.path, studied.change("{{Front}}", name="New"))
        assert renamed.status_code == 200, renamed.text

    response = await change

    assert response.json()["code"] == code
    assert await studied.stored() == ("{{Front}}", 2)


async def test_ac_wp107_changes_that_wait_for_a_check_do_not_use_all_the_connections(
    studied: Studied, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await studied.note("a", "b")
    async with paused(monkeypatch) as pause:
        change = studied.patch(studied.change())
        await pause.reached(change)
        async with asyncio.timeout(90):
            saved = await asyncio.gather(*(studied.note(f"n{n}", "x") for n in range(30)))
            edited = await studied.api.patch(note_path(first), {"tags": ["x"]})
            read = await studied.api.get("/api/v1/notes")
        assert not change.done()
        assert studied.api.site.app.state.engine.pool.checkedout() == 0

    assert (len(saved), edited.status_code, read.status_code) == (30, 200, 200)
    assert (await change).status_code == 200


async def test_ac_wp107_nothing_is_checked_twice_when_nothing_changed(
    studied: Studied, monkeypatch: pytest.MonkeyPatch
) -> None:
    await studied.note("a", "b")
    async with paused(monkeypatch) as pause:
        change = studied.patch(studied.change())
        await pause.reached(change)
        response = await pause.result(change)

    assert (response.status_code, len(pause.calls)) == (200, 1)


async def test_ac_wp107_the_check_of_another_user_does_not_take_the_turn(
    studied: Studied,
) -> None:
    await studied.note("a", "b")
    studied.api.site.app.state.template_checks.add(uuid4())

    response = await studied.patch(studied.change())

    assert response.status_code == 200
