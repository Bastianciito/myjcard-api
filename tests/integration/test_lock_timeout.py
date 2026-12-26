import asyncio

import pytest
from sqlalchemy import text

from tests.integration.api import DECKS, Api, problem

pytestmark = pytest.mark.anyio


async def test_ac_wp106_the_api_waits_at_most_five_seconds_for_a_lock(shared_api: Api) -> None:
    api = shared_api
    assert await api.site.rows("SHOW lock_timeout") == [("5s",)]

    async with api.site.app.state.session_factory() as holder:
        await holder.execute(text("SELECT 1 FROM app.users FOR UPDATE"))
        async with asyncio.timeout(20):
            response = await api.post(DECKS, {"name": "a"})
        await holder.rollback()

    assert problem(response) == (409, "conflict")
    assert await api.site.rows("SELECT count(*) FROM app.decks") == [(0,)]
