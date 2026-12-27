import os
import statistics
import time
from typing import Any

import pytest

from tests.integration.api import Api
from tests.integration.study import REVIEWS, answer, next_of

pytestmark = pytest.mark.anyio

CARDS = 100_000
DECKS = 10
BUDGET_SECONDS = int(os.environ.get("STUDY_P95_BUDGET_MS", "1000")) / 1000

SEED_NOTES = (
    "INSERT INTO app.notes (user_id, note_type_id, allow_duplicates, fields, sort_field, "
    "checksum) SELECT t.user_id, t.id, false, jsonb_build_object(f.id::text, 'front ' || n, "
    "b.id::text, 'back ' || n), 'front ' || n, sha256(convert_to('s' || n, 'UTF8')) "
    "FROM app.note_types t "
    "JOIN app.note_type_fields f ON f.note_type_id = t.id AND f.ord = 0 "
    "JOIN app.note_type_fields b ON b.note_type_id = t.id AND b.ord = 1, "
    "generate_series(1, :count) n WHERE t.name = 'Básica'"
)
SEED_CARDS = (
    "WITH numbered AS (SELECT n.id, n.note_type_id, row_number() OVER (ORDER BY n.id) AS number "
    "FROM app.notes n), placed AS (SELECT id, row_number() OVER (ORDER BY id) - 1 AS place "
    "FROM app.decks WHERE parent_id IS NOT NULL) "
    "INSERT INTO app.cards (note_id, deck_id, template_id, new_position, state, due, "
    "last_review, stability, difficulty, reps, interval_days) "
    "SELECT n.id, d.id, t.id, n.number, "
    "CASE WHEN n.number % 5 < 2 THEN 0 ELSE 2 END, "
    "CASE WHEN n.number % 5 >= 2 THEN timestamptz '2026-12-25 12:00+00' "
    "+ ((n.number % 60) - 5) * interval '1 day' END, "
    "CASE WHEN n.number % 5 >= 2 THEN timestamptz '2026-12-10 12:00+00' END, "
    "CASE WHEN n.number % 5 >= 2 THEN 10 END, CASE WHEN n.number % 5 >= 2 THEN 5 END, "
    "CASE WHEN n.number % 5 >= 2 THEN 3 ELSE 0 END, "
    "CASE WHEN n.number % 5 >= 2 THEN 10 ELSE 0 END "
    "FROM numbered n JOIN placed d ON d.place = n.number % :decks "
    "JOIN app.note_type_templates t ON t.note_type_id = n.note_type_id AND t.ord = 0"
)
SEED_HISTORY = (
    "INSERT INTO app.review_logs (user_id, card_id, client_review_id, rating, state_before, "
    "snapshot_before, reviewed_at, duration_ms) "
    "SELECT n.user_id, c.id, uuidv7(), 3, 2, jsonb_build_object('due', "
    "'2026-12-25T12:00:00+00:00', 'last_review', '2026-12-10T12:00:00+00:00'), "
    "timestamptz '2026-12-25 11:00+00' - (row_number() OVER ()) % :days * interval '1 day', 1000 "
    "FROM app.cards c JOIN app.notes n ON n.id = c.note_id WHERE c.state = 2 LIMIT :count"
)
DUE = (
    "SELECT id, version FROM app.cards WHERE state = 2 AND due < '2026-12-25 12:00+00' "
    "ORDER BY id LIMIT 100"
)


async def test_wp108_ac_p95_of_an_answer_with_100000_cards_is_within_its_budget(
    shared_api: Api,
) -> None:
    api = shared_api
    root = await api.deck("root")
    for number in range(DECKS):
        await api.deck(f"deck {number}", root)
    await api.site.change(SEED_NOTES, count=CARDS)
    await api.site.change(SEED_CARDS, decks=DECKS)
    await api.site.change(SEED_HISTORY, days=60, count=4_000)
    await api.site.change("ANALYZE app.cards")
    await api.site.change("ANALYZE app.notes")
    cards: list[dict[str, Any]] = [
        {"id": str(card_id), "version": version} for card_id, version in await api.site.rows(DUE)
    ]
    taken: list[float] = []
    of_next: list[float] = []

    for card in cards:
        before = time.perf_counter()
        response = await api.post(REVIEWS, answer(card, deck_id=root["id"]))
        taken.append(time.perf_counter() - before)
        assert response.status_code == 200, response.text

    for _ in range(20):
        before = time.perf_counter()
        response_of_next = await api.get(next_of(root), limit=20)
        of_next.append(time.perf_counter() - before)
        assert len(response_of_next.json()["cards"]) == 20

    p95 = statistics.quantiles(taken, n=20)[-1]
    print(  # noqa: T201
        f"reviews={len(taken)} median={statistics.median(taken) * 1000:.0f}ms "
        f"p95={p95 * 1000:.0f}ms max={max(taken) * 1000:.0f}ms "
        f"next_median={statistics.median(of_next) * 1000:.0f}ms"
    )
    assert len(taken) == 100
    assert response.json()["counts"]["review"] > 0
    assert p95 < BUDGET_SECONDS
