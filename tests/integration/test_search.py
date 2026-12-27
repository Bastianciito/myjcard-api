import asyncio
import io
import json
from datetime import timedelta
from random import Random
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.domain.markup import Audio, Image, parse_markup
from fastapi import FastAPI
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.conftest import log_lines
from tests.integration.accounts import delete_accounts
from tests.integration.api import NOTE_TYPES, Api, problem, signed_in, statements
from tests.integration.conftest import DatabaseServer
from tests.integration.notes import (
    BASIC,
    NOTES,
    REVERSED,
    basic,
    cloze,
    create,
    found,
    notes_of,
)
from tests.integration.test_database_errors import owner_settings, traced_app

__all__ = ["owner_settings", "traced_app"]

pytestmark = pytest.mark.anyio

MEDIA = "0193f6d0-7c1a-7e52-9b1f-3d2c4b5a6978"
IMAGE = f"![gato](media:{MEDIA})"
AUDIO = f"[audio](media:{MEDIA})"
CARD = "UPDATE app.cards SET {} WHERE note_id = :note"
REVIEW = "state = 2, due = now(), last_review = now() - interval '2 days'"


async def made(api: Api, deck: dict[str, Any], front: str, **options: Any) -> dict[str, Any]:
    return await create(api, deck, basic(front, **options))


async def set_cards(api: Api, note: dict[str, Any], assignment: str) -> None:
    await api.site.change(CARD.format(assignment), note=UUID(note["id"]))


async def test_ac_wp107_a_word_is_found_in_the_first_field_without_looking_at_case(
    api: Api,
) -> None:
    deck = await api.deck("deck")
    await made(api, deck, "El **Gato** negro", back="perro")
    await made(api, deck, "{猫|ねこ}です")
    await made(api, deck, "CAFÉ 50% a_b c\\d")

    assert await found(api, "gato") == ["El Gato negro"]
    assert await found(api, "perro") == []
    assert await found(api, "猫で") == ["猫です"]
    assert await found(api, "cafe\u0301") == ["CAFÉ 50% a_b c\\d"]
    assert await found(api, '"gato negro"') == ["El Gato negro"]
    assert await found(api, '"negro gato"') == []
    assert await found(api, "negro el") == ["El Gato negro"]
    assert await found(api, "0% _ \\") == ["CAFÉ 50% a_b c\\d"]
    assert await found(api, "%") == ["CAFÉ 50% a_b c\\d"]
    assert await found(api, "a%b") == []


async def test_ac_wp107_a_minus_leaves_out_what_meets_the_condition(api: Api) -> None:
    deck = await api.deck("deck")
    await made(api, deck, "one", tags=["x"])
    await made(api, deck, "two")

    assert await found(api, "-tag:x") == ["two"]
    assert await found(api, "-two -one") == []
    assert await found(api, "o -tw") == ["one"]


async def test_ac_wp107_a_deck_includes_its_subdecks(api: Api) -> None:
    parent = await api.deck("Idiomas")
    child = await api.deck("Japonés N5", parent)
    other = await api.deck("Japonés N5")
    await made(api, parent, "one")
    await made(api, child, "two")
    await made(api, other, "three")

    assert await found(api, "deck:idiomas") == ["one", "two"]
    assert await found(api, 'deck:"Idiomas::japonés n5"') == ["two"]
    assert await found(api, '-deck:"Idiomas"') == ["three"]
    assert await found(api, "deck:Nothing") == []
    assert await found(api, "-deck:Nothing") == ["one", "two", "three"]
    assert await found(api, 'deck:"Idiomas::Nothing"') == []


async def test_ac_wp107_a_tag_is_exact(api: Api) -> None:
    deck = await api.deck("deck")
    await made(api, deck, "one", tags=["jlpt::N5", "Café"])
    await made(api, deck, "two", tags=["jlpt"])

    assert await found(api, "tag:JLPT::n5") == ["one"]
    assert await found(api, "tag:jlpt") == ["two"]
    assert await found(api, "tag:cafe\u0301") == ["one"]
    assert await found(api, "tag:jl") == []


async def test_ac_wp107_a_note_type_is_named_without_looking_at_case(api: Api) -> None:
    deck = await api.deck("deck")
    await made(api, deck, "one")
    await create(api, deck, {"note_type": REVERSED, "fields": {"Anverso": "two", "Reverso": "x"}})

    assert await found(api, f"note:{BASIC.upper()}") == ["one"]
    assert await found(api, f'note:"{REVERSED}"') == ["two"]
    assert await found(api, "note:Nothing") == []


async def test_ac_wp107_the_state_of_the_cards_is_searched(api: Api) -> None:
    deck = await api.deck("deck")
    await made(api, deck, "fresh")
    due = await made(api, deck, "due")
    later = await made(api, deck, "later")
    learning = await made(api, deck, "learning")
    answered = await made(api, deck, "answered")
    asleep = await made(api, deck, "asleep")
    await api.site.change(
        CARD.format("state = 2, due = :due, last_review = :last"),
        note=UUID(due["id"]),
        due=api.site.clock.now,
        last=api.site.clock.now.replace(day=20),
    )
    for note, state, due_at, last in (
        (later, 2, 28, 20),
        (learning, 1, 25, 25),
        (answered, 2, 25, 25),
        (asleep, 2, 25, 20),
    ):
        await api.site.change(
            CARD.format("state = :state, step = :step, due = :due, last_review = :last"),
            note=UUID(note["id"]),
            state=state,
            step=0 if state == 1 else None,
            due=api.site.clock.now.replace(day=due_at),
            last=api.site.clock.now.replace(day=last, hour=11),
        )
    await set_cards(api, asleep, "suspended = true")

    assert await found(api, "is:new") == ["fresh"]
    assert await found(api, "is:due") == ["due", "learning"]
    assert await found(api, "is:suspended") == ["asleep"]
    assert await found(api, "-is:new -is:due -is:suspended") == ["later", "answered"]
    await set_cards(api, due, "buried_until = '2026-12-26'")
    assert await found(api, "is:due") == ["learning"]


async def test_ac_wp107_lapses_are_compared(api: Api) -> None:
    deck = await api.deck("deck")
    for count in (0, 3, 5):
        note = await made(api, deck, f"l{count}")
        await set_cards(api, note, f"lapses = {count}")

    assert await found(api, "prop:lapses>3") == ["l5"]
    assert await found(api, "prop:lapses>=3") == ["l3", "l5"]
    assert await found(api, "prop:lapses<3") == ["l0"]
    assert await found(api, "prop:lapses<=3") == ["l0", "l3"]
    assert await found(api, "prop:lapses=3") == ["l3"]
    assert await found(api, "prop:lapses!=3") == ["l0", "l5"]


@pytest.mark.parametrize(
    ("kind", "with_it", "without"),
    [
        (
            "image",
            [
                IMAGE,
                f"a\n\\\\{IMAGE}",
                f"![a\\](media:{MEDIA.upper()})",
                f"![a \\[ b](media:{MEDIA})",
                f"![audio](media:{MEDIA})",
                f"![{{a|b}}](media:{MEDIA})",
                f"{{{{c1::{IMAGE}|x}}}}",
            ],
            [
                AUDIO,
                f"\\{IMAGE}",
                "![x](http://a/b.png)",
                f"![a\nb](media:{MEDIA})",
                "![x]",
                f"![a \\] b](media:{MEDIA})",
                f"{{{IMAGE}|reading}}",
            ],
        ),
        (
            "audio",
            [AUDIO, f"x {AUDIO}", f"\\\\{AUDIO}", f"{{{{c1::{AUDIO}|x}}}}"],
            [
                IMAGE,
                f"\\{AUDIO}",
                "[audio](media:123)",
                "audio",
                f"![audio](media:{MEDIA})",
                f"{{x|{AUDIO}}}",
            ],
        ),
    ],
)
async def test_ac_wp107_media_is_read_from_the_text_of_the_fields(
    api: Api, kind: str, with_it: list[str], without: list[str]
) -> None:
    deck = await api.deck("deck")
    for number, value in enumerate(with_it):
        await made(api, deck, f"yes {number}", back=value)
    for number, value in enumerate(without):
        await made(api, deck, f"no {number}", back=value)

    assert await found(api, f"has:{kind}") == [f"yes {number}" for number in range(len(with_it))]


async def test_ac_wp107_every_condition_is_met_by_the_note(api: Api) -> None:
    deck = await api.deck("deck")
    await made(api, deck, "gato uno", tags=["n5"])
    await made(api, deck, "gato dos", tags=["n4"])

    assert await found(api, "gato tag:n5 deck:deck is:new note:Básica") == ["gato uno"]


async def test_ac_wp107_every_value_searched_is_a_bound_parameter(shared_api: Api) -> None:
    api = shared_api
    deck = await api.deck("deck")
    await made(api, deck, "a")
    hostile = "'); DROP TABLE app.notes; --"
    query = (
        f'"{hostile}" tag:"{hostile.replace(" ", "")}" note:"{hostile}" deck:"{hostile}" '
        "prop:lapses>987654321"
    )

    with statements(api) as sent:
        assert await found(api, query) == []
        assert await found(api, f'-"{hostile}" has:image') == []

    assert sent
    for statement in sent:
        for value in ("DROP", "987654321", "media:"):
            assert value not in statement
    assert await found(api, "") == ["a"]


@pytest.mark.parametrize(
    ("query", "position"),
    [('SearchSecret "open', 13), ("SearchSecret is:old", 16), ("x" * 501, 500)],
)
async def test_ac_wp107_a_search_badly_written_gives_the_position(
    api: Api, query: str, position: int
) -> None:
    response = await api.get(NOTES, q=query)

    assert problem(response) == (422, "invalid_search")
    assert response.json()["errors"] == [
        {"loc": ["query", "q"], "msg": f"error at character {position}", "type": "invalid_search"}
    ]
    assert "SearchSecret" not in response.text


async def test_ac_wp107_a_search_leaves_no_search_text_in_a_log_or_span(
    traced_app: tuple[FastAPI, InMemorySpanExporter],
    log_stream: io.StringIO,
    migrated_database: DatabaseServer,
) -> None:
    app, exporter = traced_app
    owner = migrated_database.url("myjcard_owner")
    await delete_accounts(owner)
    try:
        async with signed_in(app) as api:
            bad = await api.get(NOTES, q='SearchSecret "open')
            good = await api.get(NOTES, q="SearchSecret deck:SearchSecret tag:SearchSecret")
    finally:
        await delete_accounts(owner)

    assert (bad.status_code, good.status_code) == (422, 200)
    spans = exporter.get_finished_spans()
    assert any("app.notes" in span.to_json() for span in spans)
    recorded = json.dumps(log_lines(log_stream)) + "".join(span.to_json() for span in spans)
    assert "searchsecret" not in recorded.lower()


async def test_ac_wp107_a_search_uses_the_type_of_the_note(api: Api) -> None:
    deck = await api.deck("deck")
    await create(api, deck, cloze("{{c1::Tokio::capital}} es"))
    await api.post(
        NOTE_TYPES,
        {
            "name": "Own",
            "fields": [{"name": "F"}],
            "templates": [{"name": "t", "front": "{{F}}", "back": "x"}],
        },
    )
    await api.post(notes_of(deck), {"note_type": "Own", "fields": {"F": str(uuid4())}})

    assert await found(api, "Tokio es") == ["Tokio es"]
    assert await found(api, "capital") == []


async def test_ac_wp107_searching_media_in_marks_left_open_takes_little_time(api: Api) -> None:
    deck = await api.deck("deck")
    for number, value in enumerate(["\\" * 19_998 + "![", "![" * 10_000, "![\\]" * 5_000]):
        await made(api, deck, f"open {number}", back=value)

    async with asyncio.timeout(30):
        assert await found(api, "has:image") == []
        assert await found(api, "has:audio") == []


PIECES = (
    "!",
    "[",
    "]",
    "(",
    ")",
    "\\",
    "|",
    "{",
    "}",
    "*",
    ":",
    "-",
    " ",
    "\n",
    "\u3000",
    "a",
    "audio",
    "{{c1::",
    "}}",
    "::",
    "[audio]",
    "![",
    "](media:",
    f"{MEDIA})",
    f"(media:{MEDIA})",
    f"[audio](media:{MEDIA})",
    f"![a](media:{MEDIA})",
)
ANY_NOTE = (
    "INSERT INTO app.notes (user_id, note_type_id, allow_duplicates, fields, sort_field, "
    "checksum) SELECT t.user_id, t.id, false, jsonb_build_object('f', CAST(:value AS text)), "
    ":name, sha256(convert_to(:name, 'UTF8')) FROM app.note_types t WHERE t.name = 'Básica'"
)


def drawn(value: str, kind: type[Image] | type[Audio]) -> bool:
    return any(isinstance(token, kind) for token in parse_markup(value, clozes=True))


async def test_ac_wp107_media_agrees_with_the_parser_that_draws_the_card(api: Api) -> None:
    pick = Random(107)  # noqa: S311
    values = ["".join(pick.choice(PIECES) for _ in range(pick.randint(1, 9))) for _ in range(1_500)]
    for number, value in enumerate(values):
        await api.site.change(ANY_NOTE, value=value, name=f"{number:05}")

    for query, kind in (("has:image", Image), ("has:audio", Audio)):
        expected = [f"{number:05}" for number, value in enumerate(values) if drawn(value, kind)]
        assert len(expected) > 50
        listed: list[str] = []
        cursor: str | None = None
        while True:
            params: dict[str, str | int] = {"q": query, "limit": 200}
            if cursor:
                params["cursor"] = cursor
            body = (await api.get(NOTES, **params)).json()
            listed += [item["sort_field"] for item in body["items"]]
            cursor = body["next_cursor"]
            if cursor is None:
                break
        wrong = set(listed) ^ set(expected)
        assert not wrong, [values[int(name)] for name in sorted(wrong)[:10]]


async def test_ac_wp107_is_due_takes_the_next_20_minutes_and_no_daily_limit(api: Api) -> None:
    none = await api.created(
        "/api/v1/presets", {"name": "none", "options": {"reviews_per_day": 0, "new_per_day": 0}}
    )
    deck = await api.created("/api/v1/decks", {"name": "deck", "preset_id": none["id"]})
    now = api.site.clock.now
    for name, minutes in (("soon", 19), ("later", 21)):
        note = await made(api, deck, name)
        await api.site.change(
            "UPDATE app.cards SET state = 1, step = 0, last_review = :seen, due = :due "
            "WHERE note_id = :note",
            seen=now,
            due=now + timedelta(minutes=minutes),
            note=UUID(note["id"]),
        )
    review = await made(api, deck, "review")
    await set_cards(
        api, review, "state = 2, due = '2026-12-25 12:00+00', last_review = '2026-12-20'"
    )

    assert await found(api, "is:due") == ["soon", "review"]


async def test_ac_wp107_note_only_looks_at_the_types_of_the_user(shared_api: Api) -> None:
    with statements(shared_api) as sent:
        assert await found(shared_api, "note:Básica") == []

    [search] = [statement for statement in sent if "app.notes" in statement]
    assert "app.note_types.user_id" in search


async def test_ac_wp107_a_deck_or_type_that_does_not_exist_finds_nothing(api: Api) -> None:
    deck = await api.deck("deck")
    await made(api, deck, "a")

    assert await found(api, "deck:nothing") == []
    assert await found(api, "note:nothing") == []
    assert await found(api, "-deck:nothing") == ["a"]


async def test_ac_wp107_another_word_with_a_colon_is_text(api: Api) -> None:
    deck = await api.deck("deck")
    await made(api, deck, "N5: cat")

    assert await found(api, "N5:") == ["N5: cat"]


@pytest.mark.parametrize("query", ["is:nuevo", "has:video", "prop:reps>1", "prop:lapses~1"])
async def test_ac_wp107_an_unknown_value_of_an_operator_is_refused(api: Api, query: str) -> None:
    assert problem(await api.get(NOTES, q=query)) == (422, "invalid_search")
