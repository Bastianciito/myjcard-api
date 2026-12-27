import json
from uuid import uuid4

import pytest
from app.api.openapi import render_openapi
from fastapi.routing import APIRoute, iter_route_contexts

from tests.integration.accounts import ME
from tests.integration.api import Api, problem, statements

pytestmark = pytest.mark.anyio

OPEN_PATHS = {"/api/v1/healthz", "/api/v1/readyz"}


def read_paths(api: Api) -> list[str]:
    paths = [
        str(context.path_format)
        for context in iter_route_contexts(api.site.app.routes)
        if isinstance(context.original_route, APIRoute)
        and "GET" in (context.original_route.methods or ())
    ]
    assert set(paths) > OPEN_PATHS
    return [path for path in paths if path not in OPEN_PATHS]


def filled(path: str) -> str:
    return "/".join(str(uuid4()) if part.startswith("{") else part for part in path.split("/"))


async def read(api: Api, path: str, *sites: str) -> int:
    headers = [("Sec-Fetch-Site", site) for site in sites]
    response = await api.visitor.http.get(filled(path), headers=headers)
    if response.status_code == 403:
        assert problem(response) == (403, "origin_rejected")
    return response.status_code


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
async def test_ac_wp107_no_route_reads_for_another_site_with_the_cookie(
    shared_api: Api, site: str
) -> None:
    api = shared_api
    paths = read_paths(api)

    with statements(api) as sent:
        statuses = {path: await read(api, path, site) for path in paths}

    assert len(paths) >= 10
    assert ME in paths
    assert statuses == dict.fromkeys(paths, 403)
    assert sent == []


@pytest.mark.parametrize("sites", [(), ("same-origin",), ("none",)])
async def test_ac_wp107_the_site_itself_and_a_typed_address_read(
    api: Api, sites: tuple[str, ...]
) -> None:
    statuses = {await read(api, path, *sites) for path in read_paths(api)}

    assert statuses <= {200, 404}


async def test_ac_wp107_one_foreign_value_among_two_is_refused(api: Api) -> None:
    assert await read(api, ME, "same-origin", "cross-site") == 403


@pytest.mark.parametrize("path", sorted(OPEN_PATHS))
async def test_ac_wp107_health_checks_answer_any_site(api: Api, path: str) -> None:
    assert await read(api, path, "cross-site") == 200


async def test_ac_wp107_a_read_without_cookie_from_another_site_is_not_signed_in(
    api: Api,
) -> None:
    async with api.site.visitor() as stranger:
        response = await stranger.http.get(ME, headers={"Sec-Fetch-Site": "cross-site"})

    assert response.status_code == 401


def test_ac_wp107_the_contract_declares_the_refusal_of_every_read() -> None:
    contract = json.loads(render_openapi())
    reads = {
        path: item["get"]
        for path, item in contract["paths"].items()
        if "get" in item and path not in OPEN_PATHS
    }

    assert len(reads) >= 10
    for path, operation in reads.items():
        assert "403" in operation["responses"], path
        assert "`origin_rejected`" in operation["description"], path
