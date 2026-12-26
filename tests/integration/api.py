import asyncio
from collections.abc import AsyncIterator, Awaitable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

import httpx
from app.infra.db.study_models import CardRow, NoteRow
from app.infra.repositories.starting_content import add_starting_content
from fastapi import FastAPI
from sqlalchemy import event, insert, text

from tests.integration.accounts import ORIGIN, Clock, Site, Visitor

PRESETS = "/api/v1/presets"
DECKS = "/api/v1/decks"
NOTE_TYPES = "/api/v1/note-types"
BLOCKED = "SELECT count(*) FROM pg_stat_activity WHERE cardinality(pg_blocking_pids(pid)) > 0"


def problem(response: httpx.Response) -> tuple[int, str]:
    assert response.headers["content-type"] == "application/problem+json"
    return response.status_code, response.json()["code"]


@dataclass
class Api:
    site: Site
    visitor: Visitor

    def headers(self) -> dict[str, str]:
        return ORIGIN | {"X-CSRF-Token": self.visitor.token}

    async def get(self, path: str, **params: str | int) -> httpx.Response:
        return await self.visitor.http.get(path, params=params or None)

    async def post(self, path: str, body: object) -> httpx.Response:
        return await self.visitor.http.post(path, json=body, headers=self.headers())

    async def send(self, method: str, path: str, raw: bytes) -> httpx.Response:
        headers = self.headers() | {"Content-Type": "application/json", "If-Match": "*"}
        return await self.visitor.http.request(method, path, content=raw, headers=headers)

    async def patch(
        self, path: str, body: object, version: int | str | None = "*"
    ) -> httpx.Response:
        headers = self.headers()
        if version is not None:
            headers["If-Match"] = f'"{version}"' if isinstance(version, int) else version
        return await self.visitor.http.patch(path, json=body, headers=headers)

    async def delete(self, path: str) -> httpx.Response:
        return await self.visitor.http.delete(path, headers=self.headers())

    async def created(self, path: str, body: object) -> dict[str, Any]:
        response = await self.post(path, body)
        assert response.status_code == 201, response.text
        result: dict[str, Any] = response.json()
        return result

    async def deck(self, name: str, parent: dict[str, Any] | None = None) -> dict[str, Any]:
        body = {"name": name} | ({} if parent is None else {"parent_id": parent["id"]})
        return await self.created(DECKS, body)

    async def chain(self, levels: int) -> list[dict[str, Any]]:
        decks: list[dict[str, Any]] = []
        for level in range(levels):
            parent = decks[-1] if decks else None
            decks.append(await self.deck(f"level {level}", parent))
        return decks

    async def note_type(self, name: str) -> dict[str, Any]:
        response = await self.get(NOTE_TYPES, limit=200)
        [found] = [item for item in response.json()["items"] if item["name"] == name]
        result: dict[str, Any] = (await self.get(f"{NOTE_TYPES}/{found['id']}")).json()
        return result

    async def user_id(self) -> UUID:
        [(user_id,)] = await self.site.rows("SELECT id FROM app.users WHERE username = 'Bastián'")
        assert isinstance(user_id, UUID)
        return user_id

    async def add_note(
        self,
        note_type: dict[str, Any],
        values: list[str],
        *,
        allow_duplicates: bool = False,
        checksum: str | None = None,
    ) -> UUID:
        note_id = uuid4()
        fields = {
            field["id"]: value for field, value in zip(note_type["fields"], values, strict=True)
        }
        row = {
            "id": note_id,
            "user_id": await self.user_id(),
            "note_type_id": UUID(note_type["id"]),
            "allow_duplicates": allow_duplicates,
            "fields": fields,
            "sort_field": values[0],
            "checksum": sha256((checksum or str(note_id)).encode()).digest(),
        }
        async with self.site.app.state.session_factory.begin() as session:
            await session.execute(insert(NoteRow).values(row))
        return note_id

    async def add_card(
        self,
        note_id: UUID,
        deck: dict[str, Any],
        template_id: str,
        **values: object,
    ) -> None:
        row = {
            "note_id": note_id,
            "deck_id": UUID(deck["id"]),
            "template_id": UUID(template_id),
            "new_position": 0,
        } | values
        async with self.site.app.state.session_factory.begin() as session:
            await session.execute(insert(CardRow).values(row))

    async def noted(
        self, type_name: str, deck: dict[str, Any], values: list[str], ord_: int = 0
    ) -> tuple[dict[str, Any], UUID]:
        note_type = await self.note_type(type_name)
        note_id = await self.add_note(note_type, values)
        await self.add_card(note_id, deck, note_type["templates"][0]["id"], ord=ord_)
        return note_type, note_id


async def waiting(api: Api) -> int:
    [(blocked,)] = await api.site.rows(BLOCKED)
    return int(str(blocked))


async def one_after_the_other(
    api: Api, held: str, first: Awaitable[httpx.Response], second: Awaitable[httpx.Response]
) -> tuple[httpx.Response, httpx.Response]:
    async with api.site.app.state.session_factory() as holder:
        await holder.execute(text(held))
        tasks = []
        async with asyncio.timeout(30):
            for number, request in enumerate((first, second), start=1):
                tasks.append(asyncio.ensure_future(request))
                while await waiting(api) < number:
                    assert not tasks[-1].done(), tasks[-1].result().text
        await holder.commit()
    one, two = await asyncio.gather(*tasks)
    return one, two


async def waits_for(
    api: Api, held: str, request: Awaitable[httpx.Response]
) -> tuple[bool, httpx.Response]:
    async with api.site.app.state.session_factory() as holder:
        await holder.execute(text(held))
        async with asyncio.timeout(30):
            task = asyncio.ensure_future(request)
            while not task.done() and await waiting(api) == 0:
                pass
        was_waiting = not task.done()
        await holder.commit()
    return was_waiting, await task


@contextmanager
def statements(api: Api) -> Iterator[list[str]]:
    sent: list[str] = []

    def keep(*arguments: object) -> None:
        sent.append(str(arguments[2]))

    engine = api.site.app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", keep)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", keep)


async def add_content(site: Site) -> None:
    async with site.app.state.session_factory.begin() as session:
        [(user_id,)] = await site.rows("SELECT id FROM app.users WHERE username = 'Bastián'")
        assert isinstance(user_id, UUID)
        await add_starting_content(session, user_id)


@asynccontextmanager
async def signed_in(app: FastAPI) -> AsyncIterator[Api]:
    clock = app.state.clock = app.state.login_memory.clock = Clock()
    async with app.router.lifespan_context(app):
        site = Site(app, clock)
        await site.add_owner()
        await add_content(site)
        async with site.visitor() as visitor:
            assert (await visitor.login()).status_code == 200
            yield Api(site, visitor)
