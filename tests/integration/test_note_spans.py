import io

import pytest
from app.domain.refusals import Refusal
from app.services.clock import utc_now
from app.services.decks import DeckService
from app.services.notes import REFUSALS, NewNote, prepare_note, store_note
from app.services.refusing import refusing
from fastapi import FastAPI
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from tests.integration.accounts import delete_accounts
from tests.integration.api import signed_in
from tests.integration.conftest import DatabaseServer
from tests.integration.notes import basic, notes_of
from tests.integration.test_database_errors import owner_settings, traced_app

__all__ = ["owner_settings", "traced_app"]

pytestmark = pytest.mark.anyio


async def test_ac_wp107_a_duplicate_handled_by_a_service_does_not_mark_the_request_span(
    traced_app: tuple[FastAPI, InMemorySpanExporter],
    log_stream: io.StringIO,
    migrated_database: DatabaseServer,
) -> None:
    app, exporter = traced_app
    owner = migrated_database.url("myjcard_owner")
    skipped: list[str] = []

    @app.get("/skip-duplicate/{deck_id}")
    async def skip_duplicate(deck_id: str) -> None:
        user_id = await api.user_id()
        deck = await DeckService(app.state.session_factory, utc_now).named(user_id, ["deck"])
        assert deck is not None
        new = NewNote(note_type="Básica", fields={"Anverso": "a", "Reverso": "b"}, tags=[])
        note = await prepare_note(app.state.session_factory, user_id, deck.id, new)
        async with app.state.session_factory.begin() as session:
            for _ in range(2):
                try:
                    with refusing(REFUSALS):
                        async with session.begin_nested():
                            await store_note(session, user_id, deck.id, note)
                except Refusal as refusal:
                    skipped.append(refusal.code)

    await delete_accounts(owner)
    try:
        async with signed_in(app) as api:
            deck = await api.deck("deck")
            handled = await api.get(f"/skip-duplicate/{deck['id']}")
            refused = await api.post(notes_of(deck), basic("a"))
            [(notes,)] = await api.site.rows("SELECT count(*) FROM app.notes")
    finally:
        await delete_accounts(owner)

    assert (handled.status_code, refused.status_code, skipped, notes) == (
        200,
        409,
        ["duplicate_note"],
        1,
    )
    requests = [span for span in exporter.get_finished_spans() if span.kind is SpanKind.SERVER]
    assert len(requests) >= 3
    for span in requests:
        assert "error.type" not in (span.attributes or {}), span.name
        assert not span.events, span.name
