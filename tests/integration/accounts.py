from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache

import httpx
from app.domain.auth.networks import Client
from app.domain.auth.passwords import PasswordHash
from app.infra.repositories.accounts import Accounts, AuditEvent
from app.services import accounts
from app.services.auth import LoginMemory
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import LOCAL_ENVIRONMENT

ORIGIN = {"Origin": LOCAL_ENVIRONMENT["MYJCARD_PUBLIC_ORIGIN"]}
USERNAME = "Bastián"
PLANTED = "Contraseña plantada 1"
LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/auth/me"
COOKIE = "__Host-session"


@cache
def planted_hash() -> str:
    return str(PasswordHash.create(PLANTED))


async def delete_accounts(url: str) -> None:
    engine = create_async_engine(url, connect_args={"server_settings": {"lock_timeout": "5s"}})
    try:
        async with engine.begin() as connection:
            await connection.execute(text("TRUNCATE app.users, app.sessions, app.audit_log"))
    finally:
        await engine.dispose()


@dataclass
class Clock:
    now: datetime = datetime(2026, 12, 25, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **parts: float) -> None:
        self.now += timedelta(**parts)


@dataclass
class Site:
    app: FastAPI
    clock: Clock

    async def create_user(self) -> None:
        await accounts.create_user(
            self.app.state.session_factory, self.clock, USERNAME, "America/Santiago", PLANTED
        )

    async def add_owner(self) -> None:
        async with self.app.state.session_factory.begin() as session:
            repository = Accounts(session)
            user_id = await repository.add_user(USERNAME, planted_hash(), "America/Santiago")
            await repository.record(AuditEvent.USER_CREATED, user_id, Client(), self.clock())

    def visitor(self, address: str = "192.0.2.10") -> AbstractAsyncContextManager["Visitor"]:
        return visitor(self.app, address)

    async def rows(self, statement: str) -> list[tuple[object, ...]]:
        async with self.app.state.session_factory() as session:
            return [tuple(row) for row in await session.execute(text(statement))]

    async def change(self, statement: str, **values: object) -> None:
        async with self.app.state.session_factory.begin() as session:
            await session.execute(text(statement), values)

    def forget_logins(self) -> None:
        self.app.state.login_memory.checker.close()
        self.app.state.login_memory = LoginMemory(clock=self.clock)

    async def events(self) -> list[tuple[object, ...]]:
        return await self.rows(
            "SELECT event, user_id IS NOT NULL, host(ip), user_agent "
            "FROM app.audit_log ORDER BY created_at, id"
        )


@dataclass
class Visitor:
    http: httpx.AsyncClient
    token: str = ""

    async def login(self, password: str = PLANTED, username: str = USERNAME) -> httpx.Response:
        response = await self.http.post(
            LOGIN, json={"username": username, "password": password}, headers=ORIGIN
        )
        if response.status_code == 200:
            self.token = response.json()["csrf_token"]
        return response

    async def logout(self, **headers: str) -> httpx.Response:
        return await self.http.post(LOGOUT, headers=ORIGIN | {"X-CSRF-Token": self.token} | headers)

    def cookie(self) -> str:
        return str(self.http.cookies[COOKIE])


@asynccontextmanager
async def visitor(app: FastAPI, address: str) -> AsyncIterator[Visitor]:
    transport = httpx.ASGITransport(app=app, client=(address, 50000))
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as http:
        yield Visitor(http)
