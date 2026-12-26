from typing import Any

from tests.integration.api import DECKS, Api

NOTES = "/api/v1/notes"
CARDS = "/api/v1/cards"
BASIC = "Básica"
REVERSED = "Básica + inversa"
CLOZE = "Cloze"


def note_path(note: dict[str, Any]) -> str:
    return f"{NOTES}/{note['id']}"


def card_path(card: dict[str, Any]) -> str:
    return f"{CARDS}/{card['id']}"


def basic(front: str, back: str = "back", *, tags: list[str] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"note_type": BASIC, "fields": {"Anverso": front, "Reverso": back}}
    return body if tags is None else body | {"tags": tags}


def cloze(text: str, extra: str = "") -> dict[str, Any]:
    return {"note_type": CLOZE, "fields": {"Texto": text, "Extra": extra}}


def notes_of(deck: dict[str, Any]) -> str:
    return f"{DECKS}/{deck['id']}/notes"


async def create(api: Api, deck: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    return await api.created(notes_of(deck), body)


async def reread(api: Api, note: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = (await api.get(note_path(note))).json()
    return result


async def found(api: Api, query: str) -> list[str]:
    response = await api.get(NOTES, q=query, limit=200)
    assert response.status_code == 200, response.text
    return [item["sort_field"] for item in response.json()["items"]]


async def stored(api: Api) -> tuple[int, int]:
    [(notes, cards)] = await api.site.rows(
        "SELECT (SELECT count(*) FROM app.notes), (SELECT count(*) FROM app.cards)"
    )
    return int(str(notes)), int(str(cards))
