import asyncio
import hashlib
import io
import json
import unicodedata
from collections.abc import AsyncIterator
from http.cookies import SimpleCookie

import httpx
import pytest
from app import main
from app.config import Settings
from app.domain.auth import passwords
from app.domain.auth.passwords import PasswordHash, ScryptCost
from app.infra.password_checker import PasswordChecker
from app.services import accounts
from app.services.accounts import AccountError
from app.services.auth import LoginMemory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import log_lines
from tests.integration.accounts import (
    COOKIE,
    LOGIN,
    ME,
    ORIGIN,
    PLANTED,
    USERNAME,
    Clock,
    Site,
    Visitor,
)
from tests.integration.conftest import DatabaseServer

pytestmark = pytest.mark.anyio


@pytest.fixture
async def empty_site(
    settings: Settings, migrated_database: DatabaseServer, log_stream: io.StringIO
) -> AsyncIterator[Site]:
    url = type(settings.database_url)(migrated_database.url("myjcard_app"))
    app = main.create_app(settings.model_copy(update={"database_url": url}))
    owner = create_async_engine(migrated_database.url("myjcard_owner"))
    clock = app.state.clock = Clock()
    try:
        async with app.router.lifespan_context(app):
            yield Site(app, owner, clock)
    finally:
        async with owner.begin() as connection:
            await connection.execute(text("TRUNCATE app.users, app.sessions, app.audit_log"))
        await owner.dispose()


@pytest.fixture
async def site(empty_site: Site) -> Site:
    await empty_site.add_owner()
    return empty_site


@pytest.fixture
async def visitor(site: Site) -> AsyncIterator[Visitor]:
    async with site.visitor() as someone:
        yield someone


def problem(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


async def test_ac_wp008_a_login_opens_a_session_and_answers_like_me(
    site: Site, visitor: Visitor, log_stream: io.StringIO
) -> None:
    response = await visitor.login(username="BASTIÁN")

    assert response.status_code == 200
    body = response.json()
    assert body["user"]["username"] == USERNAME
    assert body["user"]["timezone"] == "America/Santiago"
    assert body["user"]["day_start_hour"] == 4
    assert len(body["scopes"]) == 7
    assert len(body["csrf_token"]) == 64
    me = await visitor.http.get(ME)
    assert me.json() == body
    assert {me.headers["cache-control"], response.headers["cache-control"]} == {"no-store"}
    principals = {line.get("principal") for line in log_lines(log_stream) if "http" in line}
    assert principals == {f"user:{body['user']['id']}"}


async def test_ac_wp008_the_cookie_is_locked_and_the_database_keeps_only_its_digest(
    site: Site, visitor: Visitor
) -> None:
    response = await visitor.login()

    [header] = response.headers.get_list("set-cookie")
    [morsel] = SimpleCookie(header).values()
    assert morsel.key == COOKIE
    assert (morsel["path"], morsel["samesite"], morsel["max-age"]) == ("/", "lax", "2592000")
    assert morsel["secure"]
    assert morsel["httponly"]
    assert morsel["domain"] == ""
    digest = hashlib.sha256(morsel.value.encode()).digest()
    assert await site.rows("SELECT id_sha256 FROM app.sessions") == [(digest,)]
    assert morsel.value not in response.text


async def test_ac_wp008_a_failed_login_never_says_what_was_wrong(
    site: Site, visitor: Visitor, log_stream: io.StringIO
) -> None:
    visitor.http.headers["User-Agent"] = "a" * 300
    wrong = await visitor.login("WrongLeak1 password")
    unknown = await visitor.login(username="NameLeak1")
    strange = await visitor.login(username="NameLeak1\x00")

    assert problem(wrong) == problem(unknown) == (401, "invalid_credentials")
    assert problem(strange) == (401, "invalid_credentials")
    assert "set-cookie" not in wrong.headers
    assert wrong.json()["detail"] == unknown.json()["detail"]
    failed = ("login.failed", True, "192.0.2.10", "a" * 256)
    anonymous = ("login.failed", False, "192.0.2.10", "a" * 256)
    assert (await site.events())[1:] == [failed, anonymous, anonymous]
    stored = json.dumps(await site.rows("SELECT audit_log::text FROM app.audit_log"))
    assert "Leak1" not in stored + log_stream.getvalue()


async def test_ac_wp008_an_unknown_user_costs_a_full_check(
    site: Site, visitor: Visitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    costs: list[ScryptCost] = []
    derive = passwords._derive

    def spy(password: str, salt: bytes, cost: ScryptCost, length: int) -> bytes:
        costs.append(cost)
        return derive(password, salt, cost, length)

    monkeypatch.setattr(passwords, "_derive", spy)

    await visitor.login(username="nobody")

    assert costs == [passwords.CURRENT_COST]


async def test_ac_wp008_an_older_hash_is_renewed_on_the_next_login(
    site: Site, visitor: Visitor
) -> None:
    old = str(PasswordHash.create(PLANTED, ScryptCost(log2_n=10)))
    async with site.owner.begin() as connection:
        await connection.execute(text("UPDATE app.users SET password_hash = :old"), {"old": old})

    decomposed = unicodedata.normalize("NFD", PLANTED)
    assert (await visitor.login(password=decomposed)).status_code == 200

    [(renewed,)] = await site.rows("SELECT password_hash FROM app.users")
    assert str(renewed).startswith("scrypt$17$8$1$")
    assert (await visitor.login()).status_code == 200


async def test_ac_wp008_a_login_replaces_the_session_of_its_cookie(
    site: Site, visitor: Visitor
) -> None:
    await visitor.login()
    first, token = visitor.cookie(), visitor.token
    async with site.visitor("192.0.2.11") as elsewhere:
        await elsewhere.login()
        await visitor.login()

        assert visitor.cookie() != first
        assert visitor.token != token
        assert (await elsewhere.http.get(ME)).status_code == 200
    old = await visitor.http.get(ME, headers={"Cookie": f"{COOKIE}={first}"})
    assert old.status_code == 401
    assert await site.rows("SELECT count(*) FROM app.sessions") == [(2,)]


async def test_ac_wp008_logout_ends_the_session_and_deletes_a_secure_cookie(
    site: Site, visitor: Visitor
) -> None:
    await visitor.login()
    session_id = visitor.cookie()

    response = await visitor.logout()

    assert (response.status_code, response.content) == (204, b"")
    assert response.headers["cache-control"] == "no-store"
    [morsel] = SimpleCookie(response.headers["set-cookie"]).values()
    assert (morsel.key, morsel.value) == (COOKIE, "")
    assert (morsel["path"], morsel["max-age"]) == ("/", "0")
    assert morsel["secure"]
    assert await site.rows("SELECT count(*) FROM app.sessions") == [(0,)]
    again = await visitor.http.get(ME, headers={"Cookie": f"{COOKIE}={session_id}"})
    assert problem(again) == (401, "unauthorized")


async def test_ac_wp008_only_a_successful_logout_deletes_the_cookie(
    site: Site, visitor: Visitor
) -> None:
    await visitor.login()
    old = {"Cookie": f"{COOKIE}={visitor.cookie()}"}
    await visitor.login()

    slow = await visitor.http.get(ME, headers=old)
    late = await visitor.logout(**old)
    forged = await visitor.logout(**{"X-CSRF-Token": "0" * 64})
    wrong = await visitor.login("not the password")

    answers = (slow, late, forged, wrong)
    assert [answer.status_code for answer in answers] == [401, 401, 403, 401]
    assert all("set-cookie" not in answer.headers for answer in answers)
    assert (await visitor.http.get(ME)).status_code == 200


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({"Origin": "https://evil.example"}, "origin_rejected"),
        ({"Sec-Fetch-Site": "cross-site"}, "origin_rejected"),
        ({"X-CSRF-Token": ""}, "csrf_invalid"),
        ({"X-CSRF-Token": "0" * 64}, "csrf_invalid"),
    ],
)
async def test_ac_wp008_an_unsafe_request_needs_the_origin_and_the_token(
    visitor: Visitor, headers: dict[str, str], code: str
) -> None:
    await visitor.login()

    assert problem(await visitor.logout(**headers)) == (403, code)
    assert (await visitor.http.get(ME)).status_code == 200


async def test_ac_wp008_a_token_that_is_not_ascii_or_comes_twice_gives_403(
    visitor: Visitor,
) -> None:
    await visitor.login()
    origin = (b"Origin", ORIGIN["Origin"].encode())
    good = (b"X-CSRF-Token", visitor.token.encode())

    for tokens in ([(b"X-CSRF-Token", b"\xf1\xe9")], [good, good], []):
        response = await visitor.http.post("/api/v1/auth/logout", headers=[origin, *tokens])
        assert problem(response) == (403, "csrf_invalid")
    allowed = await visitor.http.post(
        "/api/v1/auth/logout", headers=[origin, good, (b"Sec-Fetch-Site", b"same-origin")]
    )
    assert allowed.status_code == 204


async def test_ac_wp008_the_cookie_is_read_only_under_its_exact_name(visitor: Visitor) -> None:
    await visitor.login()
    name = COOKIE.encode()
    good = name + b"=" + visitor.cookie().encode()
    planted = b"=" + b"a" * 43
    visitor.http.cookies.clear()

    async def status(*cookies: bytes) -> int:
        headers = [(b"Cookie", cookie) for cookie in cookies]
        return (await visitor.http.get(ME, headers=headers)).status_code

    assert await status(good) == 200
    assert await status(b"\xa0" + name + planted + b"; " + good) == 200
    assert await status(good + b"; \xa0" + name + planted) == 200
    assert await status(good + b"; " + name + b"\xa0" + planted) == 200
    assert await status(name.lower() + planted, good + b" ") == 200
    assert await status(b"\xa0" + good) == 401
    assert await status(good + b"\xa0") == 401
    assert await status(good + b"; " + good) == 401
    assert await status(good, good) == 401
    assert await status(name + planted, good) == 401
    assert await status(good + b"; " + name) == 401


async def test_ac_wp008_a_session_lasts_14_days_unused_and_30_in_all(
    site: Site, visitor: Visitor
) -> None:
    await visitor.login()

    async def seen() -> object:
        return (await site.rows("SELECT last_seen_at FROM app.sessions"))[0][0]

    start = site.clock.now
    site.clock.advance(minutes=59)
    assert (await visitor.http.get(ME)).status_code == 200
    assert await seen() == start
    site.clock.advance(minutes=1)
    assert (await visitor.http.get(ME)).status_code == 200
    assert await seen() == site.clock.now
    site.clock.advance(days=13, hours=23, minutes=59)
    assert (await visitor.http.get(ME)).status_code == 200
    site.clock.advance(days=14)
    assert (await visitor.http.get(ME)).status_code == 401

    await visitor.login()
    for _ in range(4):
        site.clock.advance(days=7)
        assert (await visitor.http.get(ME)).status_code == 200
    site.clock.advance(days=2)
    assert problem(await visitor.http.get(ME)) == (401, "unauthorized")


async def test_ac_wp008_five_failures_make_one_address_wait(site: Site, visitor: Visitor) -> None:
    for _ in range(5):
        assert (await visitor.login("not the password")).status_code == 401

    refused = await visitor.login()

    assert problem(refused) == (429, "rate_limited")
    assert refused.headers["retry-after"] == "60"
    assert len(await site.events()) == 6
    async with site.visitor("192.0.2.11") as elsewhere:
        assert (await elsewhere.login()).status_code == 200
    site.clock.advance(minutes=1)
    assert (await visitor.login()).status_code == 200


async def test_ac_wp008_an_ipv6_network_shares_its_attempts(site: Site) -> None:
    for number in range(5):
        async with site.visitor(f"2001:db8:0:1::{number}") as someone:
            assert (await someone.login("not the password")).status_code == 401
    async with site.visitor("2001:db8:0:1:ffff::1") as someone:
        assert (await someone.login()).status_code == 429
    async with site.visitor("2001:db8:0:2::1") as someone:
        assert (await someone.login()).status_code == 200


async def test_ac_wp008_checks_run_one_at_a_time_without_stopping_the_api(
    site: Site, visitor: Visitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = most = 0
    started = asyncio.Event()
    loop = asyncio.get_running_loop()
    matches = PasswordHash.matches

    def spy(self: PasswordHash, password: str) -> bool:
        nonlocal running, most
        running += 1
        loop.call_soon_threadsafe(started.set)
        most = max(most, running)
        try:
            return matches(self, password)
        finally:
            running -= 1

    monkeypatch.setattr(PasswordHash, "matches", spy)
    monkeypatch.setattr(site.app.state.login_memory, "knows_past_networks", True)

    async def attempt(address: str) -> int:
        async with site.visitor(address) as someone:
            return (await someone.login("not the password")).status_code

    addresses = [f"198.51.100.{number}" for number in range(12)]
    logins = [asyncio.create_task(attempt(address)) for address in [*addresses, addresses[0]]]
    async with asyncio.timeout(30):
        await started.wait()
        assert (await visitor.http.get("/api/v1/healthz")).status_code == 200
        assert not any(login.done() and login.result() == 401 for login in logins)
        answers = await asyncio.gather(*logins)

    assert most == 1
    assert sorted(answers) == [401] * 9 + [429] * 4


async def test_ac_wp008_a_known_network_enters_during_a_flood_also_after_a_restart(
    site: Site, visitor: Visitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    await visitor.login()
    site.app.state.login_memory.checker.close()
    site.app.state.login_memory = LoginMemory()
    site.clock.advance(days=179)

    async def refuse(self: PasswordChecker, password: str, encoded: str | None) -> bool:
        return False

    with monkeypatch.context() as fast:
        fast.setattr(PasswordChecker, "matches", refuse)
        answers = []
        for number in range(25):
            async with site.visitor(f"198.51.100.{number}") as bot:
                answers.append((await bot.login("not the password")).status_code)
    assert answers == [401] * 20 + [429] * 5

    async with site.visitor("203.0.113.1") as stranger:
        assert (await stranger.login()).status_code == 429
    assert (await visitor.login()).status_code == 200


async def test_ac_wp008_a_password_change_during_a_login_opens_no_session(
    site: Site, visitor: Visitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = PasswordChecker.matches

    async def change_meanwhile(self: PasswordChecker, password: str, encoded: str | None) -> bool:
        found = await checked(self, password, encoded)
        await accounts.set_password(
            site.app.state.session_factory, site.clock, "another long password"
        )
        return found

    monkeypatch.setattr(PasswordChecker, "matches", change_meanwhile)

    assert (await visitor.login()).status_code == 401
    assert await site.rows("SELECT count(*) FROM app.sessions") == [(0,)]


async def test_ac_wp008_a_new_password_closes_every_session(site: Site, visitor: Visitor) -> None:
    await visitor.login()
    sessions = site.app.state.session_factory

    assert await accounts.set_password(sessions, site.clock, "another long password") == 1

    assert (await visitor.http.get(ME)).status_code == 401
    assert (await visitor.login()).status_code == 401
    assert (await visitor.login("another long password")).status_code == 200
    assert ("password.changed", True, None, None) in await site.events()


async def test_ac_wp008_two_create_user_at_once_leave_one_user(empty_site: Site) -> None:
    results = await asyncio.gather(
        *(empty_site.create_user() for _ in range(2)), return_exceptions=True
    )

    [error] = [result for result in results if result is not None]
    assert isinstance(error, AccountError)
    assert error.__suppress_context__
    assert await empty_site.rows("SELECT count(*) FROM app.users") == [(1,)]
    assert await empty_site.events() == [("user.created", True, None, None)]


async def test_ac_wp008_the_database_itself_refuses_a_second_user(site: Site) -> None:
    sessions = site.app.state.session_factory
    async with sessions() as session:
        with pytest.raises(Exception, match="uq_users_only_one"):
            await session.execute(
                text(
                    "INSERT INTO app.users (username, password_hash, timezone) "
                    "VALUES ('other', 'x', 'UTC')"
                )
            )


async def test_ac_wp008_nobody_can_change_the_password_without_a_user(empty_site: Site) -> None:
    sessions = empty_site.app.state.session_factory

    assert not await accounts.has_user(sessions)
    with pytest.raises(AccountError, match="create-user"):
        await accounts.set_password(sessions, empty_site.clock, PLANTED)


OVERDUE = """
INSERT INTO app.audit_log (event, created_at) VALUES
    ('login.failed', :now - interval '30 days'),
    ('login.failed', :now - interval '30 days' + interval '1 second'),
    ('login.succeeded', :now - interval '180 days'),
    ('login.succeeded', :now - interval '180 days' + interval '1 second')
"""
OLD_SESSIONS = """
INSERT INTO app.sessions (user_id, id_sha256, created_at, last_seen_at, expires_at)
SELECT id, sha256('unused'), :now, :now - interval '14 days', :now + interval '1 day'
FROM app.users
UNION ALL
SELECT id, sha256('ended'), :now, :now, :now FROM app.users
UNION ALL
SELECT id, sha256('open'), :now, :now, :now + interval '1 second' FROM app.users
"""


@pytest.mark.parametrize("by_login", [False, True])
async def test_ac_wp008_old_entries_are_purged_by_the_job_and_by_each_login(
    site: Site,
    visitor: Visitor,
    by_login: bool,  # noqa: FBT001
) -> None:
    async with site.owner.begin() as connection:
        for statement in (OVERDUE, OLD_SESSIONS):
            await connection.execute(
                text(statement.replace(":now", "CAST(:now AS timestamptz)")),
                {"now": site.clock.now},
            )

    if by_login:
        await visitor.login()
    else:
        purged = await accounts.purge_expired(site.app.state.session_factory, site.clock)
        assert (purged.sessions, purged.audit_entries) == (2, 2)

    extra = 1 if by_login else 0
    kept = await site.rows("SELECT event FROM app.audit_log ORDER BY event")
    assert kept == [("login.failed",), *[("login.succeeded",)] * (1 + extra), ("user.created",)]
    assert await site.rows("SELECT count(*) FROM app.sessions") == [(1 + extra,)]


async def test_ac_wp008_a_refused_login_leaves_no_trace_in_the_database(
    site: Site, visitor: Visitor
) -> None:
    await visitor.http.post(LOGIN, json={"username": USERNAME, "password": PLANTED})
    await visitor.http.post(LOGIN, content=b"x" * 5000, headers=ORIGIN)

    assert await site.events() == [("user.created", True, None, None)]
