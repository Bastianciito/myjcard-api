import io
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from app import main
from app.config import Settings
from app.infra.repositories.accounts import Accounts
from app.infra.repositories.starting_content import add_starting_content
from sqlalchemy import text

from tests.integration.accounts import planted_hash
from tests.integration.api import DECKS, NOTE_TYPES, PRESETS, Api, problem, signed_in
from tests.integration.conftest import DatabaseServer, rolled_back_sessions
from tests.integration.notes import CARDS, NOTES

pytestmark = pytest.mark.anyio


@dataclass
class Strangers:
    api: Api
    deck: str
    preset: str
    note_type: str
    field: str
    template: str


@pytest.fixture
async def strangers(
    settings: Settings, migrated_database: DatabaseServer, log_stream: io.StringIO
) -> AsyncIterator[Strangers]:
    async with rolled_back_sessions(migrated_database.url("myjcard_owner")) as sessions:
        async with sessions.begin() as session:
            await session.execute(text("DROP INDEX app.uq_users_only_one"))
        url = type(settings.database_url)(migrated_database.url("myjcard_app"))
        app = main.create_app(settings.model_copy(update={"database_url": url}))
        app.state.session_factory = sessions
        async with signed_in(app) as api:
            async with sessions.begin() as session:
                user_id = await Accounts(session).add_user("other", planted_hash(), "UTC")
                await add_starting_content(session, user_id)
            yield await theirs(api, user_id)


OTHER_PRESET = (
    "SELECT p.id FROM app.deck_presets p JOIN app.users u ON u.id = p.user_id "
    "WHERE u.username = 'other'"
)
OTHER_BASIC_TYPE = (
    "SELECT t.id, f.id, p.id FROM app.note_types t "
    "JOIN app.users u ON u.id = t.user_id "
    "JOIN app.note_type_fields f ON f.note_type_id = t.id AND f.ord = 0 "
    "JOIN app.note_type_templates p ON p.note_type_id = t.id AND p.ord = 0 "
    "WHERE u.username = 'other' AND t.name = 'Básica'"
)


async def theirs(api: Api, user_id: UUID) -> Strangers:
    [(preset,)] = await api.site.rows(OTHER_PRESET)
    [(note_type, field, template)] = await api.site.rows(OTHER_BASIC_TYPE)
    deck = uuid4()
    await api.site.change(
        "INSERT INTO app.decks (id, user_id, preset_id, name, path) "
        "VALUES (:id, :user_id, :preset, 'Theirs', text2ltree(:path))",
        id=deck,
        user_id=user_id,
        preset=preset,
        path=deck.hex,
    )
    return Strangers(api, str(deck), str(preset), str(note_type), str(field), str(template))


def answer(response: httpx.Response) -> tuple[int, str, object]:
    return (*problem(response), response.json()["detail"])


async def everything_of_others(api: Api) -> list[tuple[object, ...]]:
    return await api.site.rows(
        "SELECT 'deck', id, name::text, version, parent_id::text FROM app.decks "
        "WHERE user_id <> (SELECT id FROM app.users WHERE username = 'Bastián') "
        "UNION ALL SELECT 'preset', id, name::text, version, NULL FROM app.deck_presets "
        "WHERE user_id <> (SELECT id FROM app.users WHERE username = 'Bastián') "
        "UNION ALL SELECT 'type', id, name::text, version, NULL FROM app.note_types "
        "WHERE user_id <> (SELECT id FROM app.users WHERE username = 'Bastián') ORDER BY 1, 2"
    )


async def test_ac_wp106_the_id_of_another_user_answers_like_one_that_does_not_exist(
    strangers: Strangers,
) -> None:
    api = strangers.api
    mine = await api.deck("Mine")
    note_type = await api.created(
        NOTE_TYPES,
        {
            "name": "Own",
            "fields": [{"name": "F"}],
            "templates": [{"name": "t", "front": "{{F}}", "back": "x"}],
        },
    )
    before = await everything_of_others(api)

    def requests(deck: str, preset: str, note: str, field: str, template: str) -> list[Any]:
        [own_field] = note_type["fields"]
        [own_template] = note_type["templates"]
        return [
            lambda: api.get(f"{DECKS}/{deck}"),
            lambda: api.get(f"{DECKS}/{deck}/stats"),
            lambda: api.patch(f"{DECKS}/{deck}", {"name": "x"}),
            lambda: api.delete(f"{DECKS}/{deck}"),
            lambda: api.patch(f"{DECKS}/{mine['id']}", {"parent_id": deck}),
            lambda: api.patch(f"{DECKS}/{mine['id']}", {"preset_id": preset}),
            lambda: api.post(DECKS, {"name": "x", "parent_id": deck}),
            lambda: api.post(DECKS, {"name": "x", "preset_id": preset}),
            lambda: api.patch(f"{PRESETS}/{preset}", {"name": "x"}),
            lambda: api.delete(f"{PRESETS}/{preset}"),
            lambda: api.get(f"{NOTE_TYPES}/{note}"),
            lambda: api.patch(f"{NOTE_TYPES}/{note}", {"name": "x"}),
            lambda: api.delete(f"{NOTE_TYPES}/{note}"),
            lambda: api.patch(
                f"{NOTE_TYPES}/{note_type['id']}", {"fields": [own_field | {"id": field}]}
            ),
            lambda: api.patch(
                f"{NOTE_TYPES}/{note_type['id']}",
                {"templates": [own_template | {"id": template}]},
            ),
        ]

    known = requests(
        strangers.deck,
        strangers.preset,
        strangers.note_type,
        strangers.field,
        strangers.template,
    )
    unknown = requests(*(str(uuid4()) for _ in range(5)))

    for theirs_, missing in zip(known, unknown, strict=True):
        response = await theirs_()
        assert response.status_code == 404
        assert answer(response) == answer(await missing())
    assert await everything_of_others(api) == before


async def test_ac_wp106_lists_and_names_show_nothing_of_another_user(
    strangers: Strangers,
) -> None:
    api = strangers.api

    decks = (await api.get(DECKS)).json()["items"]
    found = (await api.get(DECKS, name="Theirs")).json()["items"]
    presets = (await api.get(PRESETS)).json()["items"]
    types = (await api.get(NOTE_TYPES)).json()["items"]

    assert decks == found == []
    assert strangers.preset not in {item["id"] for item in presets}
    assert strangers.note_type not in {item["id"] for item in types}
    assert (len(presets), len(types)) == (1, 5)
    assert (await api.post(DECKS, {"name": "Theirs"})).status_code == 201


async def test_ac_wp106_the_counters_of_every_deck_hold_no_deck_of_another_user(
    strangers: Strangers,
) -> None:
    api = strangers.api
    mine = await api.deck("Mine")

    items = (await api.get(f"{DECKS}/stats")).json()["items"]

    assert [item["deck_id"] for item in items] == [mine["id"]]


async def their_note(strangers: Strangers) -> tuple[str, str]:
    note, card = uuid4(), uuid4()
    await strangers.api.site.change(
        "INSERT INTO app.notes (id, user_id, note_type_id, allow_duplicates, fields, sort_field, "
        "checksum) SELECT :id, t.user_id, t.id, false, '{}', 'Theirs', "
        "sha256(convert_to('a', 'UTF8')) FROM app.note_types t WHERE t.id = :note_type",
        id=note,
        note_type=UUID(strangers.note_type),
    )
    await strangers.api.site.change(
        "INSERT INTO app.cards (id, note_id, deck_id, template_id, new_position) "
        "VALUES (:id, :note, :deck, :template, 1)",
        id=card,
        note=note,
        deck=UUID(strangers.deck),
        template=UUID(strangers.template),
    )
    return str(note), str(card)


THEIR_STUDY = (
    "SELECT n.version, n.sort_field, c.version, c.suspended, c.deck_id::text FROM app.notes n "
    "JOIN app.cards c ON c.note_id = n.id WHERE n.sort_field = 'Theirs'"
)


async def test_ac_wp107_the_note_or_card_of_another_user_answers_like_one_that_does_not_exist(
    strangers: Strangers,
) -> None:
    api = strangers.api
    note, card = await their_note(strangers)
    mine = await api.deck("Mine")
    body = {"note_type": "Básica", "fields": {"Anverso": "a", "Reverso": "b"}}
    my_note = await api.created(f"{DECKS}/{mine['id']}/notes", body)
    my_card = my_note["cards"][0]["id"]
    before = await api.site.rows(THEIR_STUDY)

    def requests(deck: str, note_type: str, note: str, card: str) -> list[Any]:
        return [
            lambda: api.get(f"{NOTES}/{note}"),
            lambda: api.patch(f"{NOTES}/{note}", {"tags": ["x"]}),
            lambda: api.delete(f"{NOTES}/{note}"),
            lambda: api.patch(f"{CARDS}/{card}", {"suspended": True}),
            lambda: api.patch(f"{CARDS}/{my_card}", {"deck_id": deck}),
            lambda: api.post(f"{DECKS}/{deck}/notes", body),
            lambda: api.post(f"{DECKS}/{mine['id']}/notes", body | {"note_type": note_type}),
        ]

    known = requests(strangers.deck, strangers.note_type, note, card)
    unknown = requests(*(str(uuid4()) for _ in range(4)))

    for theirs_, missing in zip(known, unknown, strict=True):
        response = await theirs_()
        assert response.status_code == 404
        assert answer(response) == answer(await missing())
    assert await api.site.rows(THEIR_STUDY) == before


async def test_ac_wp107_a_search_shows_nothing_of_another_user(strangers: Strangers) -> None:
    api = strangers.api
    await their_note(strangers)

    for query in ("", "Theirs", "deck:Theirs", "is:new", "note:Básica", "-is:due"):
        response = await api.get(NOTES, q=query)
        assert response.json()["items"] == [], query
