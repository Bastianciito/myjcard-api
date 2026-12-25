import asyncio
import sys
import unicodedata
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from app.domain.starting_content import STARTING_OPTIONS
from app.infra.db.base import Base
from app.infra.db.study_models import (
    CardRow,
    DeckPresetRow,
    DeckRow,
    FsrsParamSetRow,
    NoteRow,
    NoteTypeFieldRow,
    NoteTypeRow,
    NoteTypeTemplateRow,
    ReviewLogRow,
)
from app.infra.repositories.accounts import Accounts
from app.services import accounts
from app.services.clock import utc_now
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests.integration.accounts import PLANTED, USERNAME, delete_accounts
from tests.integration.conftest import DatabaseServer
from tests.integration.study_rows import REVIEWED_AT, STUDIED, StudyRows, violation_of

pytestmark = pytest.mark.anyio

CHECK = "23514"
UNIQUE = "23505"
RESTRICT = "23001"
FOREIGN_KEY = "23503"
NAMED = (DeckPresetRow, DeckRow, NoteTypeRow, NoteTypeFieldRow, NoteTypeTemplateRow)
OUTER_SPACE_OR_CONTROL = [
    character
    for character in map(chr, range(1, sys.maxunicode + 1))
    if character.isspace() or unicodedata.category(character) == "Cc"
]


@asynccontextmanager
async def study_rows(sessions: async_sessionmaker[AsyncSession]) -> AsyncIterator[StudyRows]:
    async with sessions() as session:
        user_id = await Accounts(session).add_user("owner", "unused", "UTC")
        rows = StudyRows(session, user_id)
        await rows.add_chain()
        yield rows


@pytest.fixture
async def rows(session_factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[StudyRows]:
    async with study_rows(session_factory) as rows:
        yield rows


def check(table: str, name: str) -> tuple[str, str]:
    return CHECK, f"ck_{table}_{name}"


async def test_ac_wp101_the_database_gives_ordered_ids_and_first_values(rows: StudyRows) -> None:
    query = (
        text(
            "INSERT INTO app.note_types (user_id, name, kind) "
            "VALUES (:user, 'first', 'standard'), (:user, 'second', 'standard') "
            "RETURNING id, css, allow_duplicates, version, created_at IS NOT NULL"
        )
        .bindparams(user=rows.user_id)
        .columns(id=NoteTypeRow.id.type)
    )
    first, second = (await rows.session.execute(query)).all()

    assert first.id.version == second.id.version == 7
    assert first.id < second.id
    assert tuple(first[1:]) == ("", False, 1, True)


@pytest.mark.parametrize("model", NAMED)
async def test_ac_wp101_a_name_has_1_to_100_visible_characters_in_nfc(
    model: type[Base], rows: StudyRows
) -> None:
    refused = check(model.__tablename__, "name")

    for name in ("a", "漢" * 100, "Japonés de viaje", "a\u3000b"):
        assert await rows.refusal(model, name=name) is None, ascii(name)
    for name in ("", "a" * 101, "Japone\u0301s", *(f"{c}a" for c in OUTER_SPACE_OR_CONTROL)):
        assert await rows.refusal(model, name=name) == refused, ascii(name)
    for name in ("a ", "a\u3000", "a\tb", "a\x7fb", "a\x9fb"):
        assert await rows.refusal(model, name=name) == refused, ascii(name)


@pytest.mark.parametrize("name", ["A::B", ":A", "A:", ":"])
async def test_ac_wp101_a_deck_name_cannot_look_like_a_path(name: str, rows: StudyRows) -> None:
    assert await rows.refusal(DeckRow, name=name) == check("decks", "name_colons")


async def test_ac_wp101_a_deck_name_can_have_a_colon_inside(rows: StudyRows) -> None:
    assert await rows.refusal(DeckRow, name="N5: verbos") is None


@pytest.mark.parametrize("first", ["Japonés", "japonés", "JAPONÉS"])
async def test_ac_wp101_siblings_cannot_share_a_name(first: str, rows: StudyRows) -> None:
    taken = (UNIQUE, "uq_decks_user_id_parent_id_name")
    await rows.add(DeckRow, name=first)
    parent = rows.ids[DeckRow]
    child = uuid4()
    inside = {"id": child, "parent_id": parent, "path": f"{parent.hex}.{child.hex}"}

    assert await rows.refusal(DeckRow, name="Japonés") == taken
    await rows.add(DeckRow, name="Japonés", **inside)
    other = uuid4()
    again = {"id": other, "parent_id": parent, "path": f"{parent.hex}.{other.hex}"}
    assert await rows.refusal(DeckRow, name="JAPONÉS", **again) == taken


@pytest.mark.parametrize("model", [DeckPresetRow, NoteTypeRow])
async def test_ac_wp101_presets_and_note_types_have_one_name_per_user(
    model: type[Base], rows: StudyRows
) -> None:
    await rows.add(model, name="Básica")

    assert await rows.refusal(model, name="BÁSICA") == (
        UNIQUE,
        f"uq_{model.__tablename__}_user_id_name",
    )


async def test_ac_wp101_a_path_ends_in_the_deck_and_has_up_to_10_levels(rows: StudyRows) -> None:
    deck = uuid4()
    above = ".".join(uuid4().hex for _ in range(9))

    assert await rows.refusal(DeckRow, id=deck, path=f"{above}.{deck.hex}") is None
    assert await rows.refusal(DeckRow, id=deck, path=f"{'a.' * 10}{deck.hex}") == check(
        "decks", "depth"
    )
    for path in ("", uuid4().hex, f"{deck.hex}.{uuid4().hex}"):
        assert await rows.refusal(DeckRow, id=deck, path=path) == check("decks", "path"), path


async def test_ac_wp101_the_path_finds_a_deck_and_everything_below(rows: StudyRows) -> None:
    parent, child = rows.ids[DeckRow], uuid4()
    await rows.add(DeckRow)
    await rows.add(DeckRow, id=child, parent_id=parent, path=f"{parent.hex}.{child.hex}")

    below = select(DeckRow.id).where(DeckRow.path.op("<@")(text("CAST(:path AS ltree)")))
    found = await rows.session.scalars(below, {"path": parent.hex})
    path = await rows.session.scalar(select(DeckRow.path).where(DeckRow.id == child))

    assert set(found) == {parent, child}
    assert path == f"{parent.hex}.{child.hex}"


INTEGER_OPTIONS = {
    "new_per_day": (0, 9_999),
    "reviews_per_day": (0, 9_999),
    "maximum_interval": (1, 36_500),
    "leech_threshold": (1, 9_999),
}


def options_with(name: str, value: object) -> dict[str, object]:
    return {"options": dict(STARTING_OPTIONS) | {name: value}}


@pytest.mark.parametrize("name", INTEGER_OPTIONS)
async def test_ac_wp101_a_number_of_a_preset_stays_in_its_range(name: str, rows: StudyRows) -> None:
    lowest, highest = INTEGER_OPTIONS[name]
    refused = check("deck_presets", name)
    without = {key: value for key, value in STARTING_OPTIONS.items() if key != name}

    for value in (lowest, highest):
        assert await rows.refusal(DeckPresetRow, **options_with(name, value)) is None, value
    for wrong in (lowest - 1, highest + 1, lowest + 0.5, str(lowest), None, True, [lowest]):
        assert await rows.refusal(DeckPresetRow, **options_with(name, wrong)) == refused, wrong
    assert await rows.refusal(DeckPresetRow, options=without) == refused


@pytest.mark.parametrize("name", ["learning_steps", "relearning_steps"])
async def test_ac_wp101_a_preset_has_up_to_10_steps_of_1_second_to_365_days(
    name: str, rows: StudyRows
) -> None:
    refused = check("deck_presets", name)
    year = 365 * 86_400
    without = {key: value for key, value in STARTING_OPTIONS.items() if key != name}

    for value in ([], [1], [year] * 10):
        assert await rows.refusal(DeckPresetRow, **options_with(name, value)) is None, value
    wrong: object
    for wrong in ([1] * 11, [60, 0], [year + 1], [1.5], ["60"], [None], [[60]], 60, None, {}):
        assert await rows.refusal(DeckPresetRow, **options_with(name, wrong)) == refused, wrong
    assert await rows.refusal(DeckPresetRow, options=without) == refused


@pytest.mark.parametrize("retention", [0.69, 1.0, float("nan")])
async def test_ac_wp101_a_retention_outside_its_range_is_refused(
    retention: float, rows: StudyRows
) -> None:
    refused = check("deck_presets", "desired_retention")
    assert await rows.refusal(DeckPresetRow, desired_retention=retention) == refused


@pytest.mark.parametrize("retention", [0.70, 0.99])
async def test_ac_wp101_both_ends_of_the_retention_are_accepted(
    retention: float, rows: StudyRows
) -> None:
    assert await rows.refusal(DeckPresetRow, desired_retention=retention) is None


async def test_ac_wp101_a_user_has_one_default_preset(rows: StudyRows) -> None:
    await rows.add(DeckPresetRow, is_default=True)

    assert await rows.refusal(DeckPresetRow, is_default=True) == (UNIQUE, "uq_deck_presets_default")


REFUSED_VALUES: list[tuple[type[Base], str, Mapping[str, object]]] = [
    (DeckPresetRow, "algorithm", {"algorithm": "other"}),
    (FsrsParamSetRow, "parameters", {"parameters": [0.5] * 20}),
    (FsrsParamSetRow, "parameters", {"parameters": [0.5] * 22}),
    (FsrsParamSetRow, "parameters", {"parameters": [0.5] * 20 + ["0.5"]}),
    (FsrsParamSetRow, "parameters", {"parameters": {"0": 0.5}}),
    (FsrsParamSetRow, "status", {"status": "other"}),
    (FsrsParamSetRow, "review_count", {"review_count": -1}),
    (NoteTypeRow, "kind", {"kind": "other"}),
    (NoteTypeRow, "css", {"css": "a" * 20_001}),
    (NoteTypeFieldRow, "ord", {"ord": -1}),
    (NoteTypeFieldRow, "ord", {"ord": 50}),
    (NoteTypeFieldRow, "name_in_tags", {"name": "FrontSide"}),
    *((NoteTypeFieldRow, "name_in_tags", {"name": f"a{c}b"}) for c in "{}:"),
    *((NoteTypeFieldRow, "name_in_tags", {"name": f"{c}a"}) for c in "#^/!&>="),
    (NoteTypeTemplateRow, "ord", {"ord": -1}),
    (NoteTypeTemplateRow, "ord", {"ord": 20}),
    (NoteTypeTemplateRow, "front", {"front": "a" * 20_001}),
    (NoteTypeTemplateRow, "front", {"front": "e\u0301"}),
    (NoteTypeTemplateRow, "back", {"back": "a" * 20_001}),
    (NoteTypeTemplateRow, "back", {"back": "e\u0301"}),
    (NoteRow, "fields", {"fields": ["text"]}),
    (NoteRow, "checksum", {"checksum": b"short"}),
    (CardRow, "ord", {"ord": -1}),
    (CardRow, "ord", {"ord": 1000}),
    (CardRow, "state", {"state": 4} | {"due": REVIEWED_AT, "last_review": REVIEWED_AT}),
    *(
        (CardRow, "stability", STUDIED | {"stability": value})
        for value in (0.0, -1.0, float("inf"), float("-inf"), float("nan"))
    ),
    *(
        (CardRow, "difficulty", STUDIED | {"difficulty": value})
        for value in (0.99, 10.01, float("inf"), float("nan"))
    ),
    (CardRow, "new", {"due": REVIEWED_AT}),
    (CardRow, "new", {"stability": 1.0}),
    (CardRow, "new", {"difficulty": 5.0}),
    (CardRow, "new", {"last_review": REVIEWED_AT}),
    (CardRow, "studied", STUDIED | {"due": None}),
    (CardRow, "studied", STUDIED | {"last_review": None}),
    (CardRow, "step", {"step": 0}),
    (CardRow, "step", STUDIED | {"step": 0}),
    (CardRow, "step", STUDIED | {"state": 1}),
    (CardRow, "step", STUDIED | {"state": 3, "step": -1}),
    (CardRow, "ease_factor", STUDIED | {"ease_factor": 0}),
    (CardRow, "counters", {"interval_days": -1}),
    (CardRow, "counters", {"reps": -1}),
    (CardRow, "counters", {"lapses": -1}),
    (ReviewLogRow, "rating", {"rating": 0}),
    (ReviewLogRow, "rating", {"rating": 5}),
    (ReviewLogRow, "state_before", {"state_before": 4}),
    (ReviewLogRow, "snapshot_before", {"snapshot_before": []}),
    (ReviewLogRow, "duration_ms", {"duration_ms": -1}),
]


@pytest.mark.parametrize(("model", "constraint", "changes"), REFUSED_VALUES)
async def test_ac_wp101_a_value_out_of_range_is_refused(
    model: type[Base], constraint: str, changes: Mapping[str, object], rows: StudyRows
) -> None:
    assert await rows.refusal(model, **changes) == check(model.__tablename__, constraint)


@pytest.mark.parametrize(
    ("model", "changes"),
    [
        (DeckPresetRow, {"algorithm": "sm2"}),
        (NoteTypeRow, {"css": "漢" * 20_000}),
        (NoteTypeFieldRow, {"ord": 49, "name": "a#^/!&>="}),
        (NoteTypeFieldRow, {"name": "frontside"}),
        (NoteTypeTemplateRow, {"ord": 19, "front": "漢" * 20_000, "back": "漢" * 20_000}),
        (CardRow, {"ord": 999}),
        (CardRow, STUDIED),
        (CardRow, STUDIED | {"stability": 5e-324, "difficulty": 1.0}),
        (CardRow, STUDIED | {"stability": sys.float_info.max, "difficulty": 10.0}),
        (CardRow, STUDIED | {"state": 1, "step": 0}),
        (CardRow, STUDIED | {"state": 3, "step": 9}),
    ],
)
async def test_ac_wp101_the_ends_of_each_range_are_accepted(
    model: type[Base], changes: Mapping[str, object], rows: StudyRows
) -> None:
    assert await rows.refusal(model, **changes) is None


@pytest.mark.parametrize(
    ("model", "constraint", "same"),
    [
        (NoteTypeFieldRow, "uq_note_type_fields_note_type_id_ord", "ord"),
        (NoteTypeFieldRow, "uq_note_type_fields_note_type_id_name", "name"),
        (NoteTypeTemplateRow, "uq_note_type_templates_note_type_id_ord", "ord"),
        (CardRow, "uq_cards_note_id_template_id_ord", "ord"),
        (ReviewLogRow, "review_logs_client_idx", "client_review_id"),
    ],
)
async def test_ac_wp101_what_must_be_unique_is_unique(
    model: type[Base], constraint: str, same: str, rows: StudyRows
) -> None:
    column = model.__table__.c[same]
    used = await rows.session.scalar(select(column).where(model.__table__.c.id == rows.ids[model]))

    assert await rows.refusal(model, **{same: used}) == (UNIQUE, constraint)


@pytest.mark.parametrize(
    ("model", "constraint"),
    [
        (DeckRow, "fk_cards_deck_id_decks"),
        (DeckPresetRow, "fk_decks_preset_id_deck_presets"),
        (NoteTypeRow, "fk_notes_note_type_id_note_types"),
        (NoteTypeTemplateRow, "fk_cards_template_id_note_type_templates"),
    ],
)
async def test_ac_wp101_what_is_in_use_cannot_be_deleted(
    model: type[Base], constraint: str, rows: StudyRows
) -> None:
    table = model.__table__
    statement = delete(model).where(table.c.id == rows.ids[model])

    assert await rows.violation(statement) == (RESTRICT, constraint)


async def test_ac_wp101_the_active_parameters_cannot_be_deleted(rows: StudyRows) -> None:
    active = rows.ids[FsrsParamSetRow]
    preset = DeckPresetRow.id == rows.ids[DeckPresetRow]
    await rows.session.execute(
        update(DeckPresetRow).where(preset).values(active_param_set_id=active)
    )

    assert await rows.violation(delete(FsrsParamSetRow)) == (
        RESTRICT,
        "fk_deck_presets_active_param_set_id_fsrs_param_sets",
    )
    await rows.session.execute(delete(NoteRow))
    await rows.session.execute(delete(DeckRow))
    assert await rows.violation(delete(DeckPresetRow).where(preset)) is None


async def test_ac_wp101_an_unused_note_type_goes_with_its_fields_and_templates(
    rows: StudyRows,
) -> None:
    await rows.session.execute(delete(NoteRow))

    assert await rows.violation(delete(NoteTypeRow)) is None
    for model in (NoteTypeFieldRow, NoteTypeTemplateRow):
        assert await rows.session.scalar(select(func.count()).select_from(model)) == 0


async def test_ac_wp101_an_unused_preset_goes_with_its_fsrs_parameters(rows: StudyRows) -> None:
    await rows.session.execute(delete(NoteRow))
    await rows.session.execute(delete(DeckRow))

    assert await rows.violation(delete(DeckPresetRow)) is None
    assert await rows.session.scalar(select(func.count()).select_from(FsrsParamSetRow)) == 0


async def test_ac_wp101_a_deck_goes_with_its_subdecks_only_without_cards(rows: StudyRows) -> None:
    top, child = uuid4(), rows.ids[DeckRow]
    await rows.add(DeckRow, id=top, path=top.hex)
    await rows.session.execute(
        update(DeckRow)
        .where(DeckRow.id == child)
        .values(parent_id=top, path=f"{top.hex}.{child.hex}")
    )
    delete_top = delete(DeckRow).where(DeckRow.id == top)

    assert await rows.violation(delete_top) == (RESTRICT, "fk_cards_deck_id_decks")
    await rows.session.execute(delete(NoteRow))
    assert await rows.violation(delete_top) is None
    assert await rows.session.scalar(select(func.count()).select_from(DeckRow)) == 0


async def test_ac_wp101_a_note_goes_with_its_cards_and_their_history(rows: StudyRows) -> None:
    await rows.session.execute(delete(NoteRow))

    for model in (CardRow, ReviewLogRow):
        assert await rows.session.scalar(select(func.count()).select_from(model)) == 0


async def test_ac_wp101_the_search_vector_is_stored_and_follows_the_sort_field(
    rows: StudyRows,
) -> None:
    await rows.session.execute(update(NoteRow).values(sort_field="猫 Gato"))
    stored = await rows.session.scalar(
        text(
            "SELECT attgenerated::text FROM pg_attribute "
            "WHERE attrelid = 'app.notes'::regclass AND attname = 'search_tsv'"
        )
    )

    matches = select(NoteRow.search_tsv.op("@@")(func.to_tsquery("simple", "gato")))
    assert (stored, await rows.session.scalar(matches)) == ("s", True)


async def test_ac_wp101_the_same_note_is_refused_only_while_duplicates_are_off(
    rows: StudyRows,
) -> None:
    same = {"checksum": b"1" * 32}
    await rows.add(NoteRow, **same)
    duplicate = (UNIQUE, "notes_dupe_idx")
    option = update(NoteTypeRow).where(NoteTypeRow.id == rows.ids[NoteTypeRow])

    assert await rows.refusal(NoteRow, **same) == duplicate
    assert await rows.refusal(NoteRow, allow_duplicates=True, **same) == (
        FOREIGN_KEY,
        "fk_notes_note_type_id_note_types",
    )

    await rows.session.execute(option.values(allow_duplicates=True))
    assert set(await rows.session.scalars(select(NoteRow.allow_duplicates))) == {True}
    copy = await rows.add(NoteRow, allow_duplicates=True, **same)
    assert await rows.violation(option.values(allow_duplicates=False)) == duplicate

    await rows.session.execute(delete(NoteRow).where(NoteRow.id == copy))
    assert await rows.violation(option.values(allow_duplicates=False)) is None
    assert set(await rows.session.scalars(select(NoteRow.allow_duplicates))) == {False}


type Shared = async_sessionmaker[AsyncSession]


@pytest.fixture
async def shared(migrated_database: DatabaseServer) -> AsyncIterator[Shared]:
    owner = migrated_database.url("myjcard_owner")
    await delete_accounts(owner)
    engine = create_async_engine(
        migrated_database.url("myjcard_app"),
        connect_args={"server_settings": {"lock_timeout": "10s"}},
    )
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        await delete_accounts(owner)


async def wait_until_blocked(sessions: Shared, task: asyncio.Task[None]) -> None:
    waiting = text("SELECT count(*) FROM pg_locks WHERE NOT granted")
    async with asyncio.timeout(10), sessions() as session:
        while not await session.scalar(waiting):
            assert not task.done(), task
            await asyncio.sleep(0.01)


async def committed_note_type(sessions: Shared) -> tuple[UUID, dict[type[Base], UUID]]:
    async with study_rows(sessions) as rows:
        await rows.session.execute(update(NoteTypeRow).values(allow_duplicates=True))
        await rows.session.commit()
        return rows.user_id, rows.ids


async def turn_duplicates_off(session: AsyncSession, ids: dict[type[Base], UUID]) -> None:
    await session.execute(
        update(NoteTypeRow).where(NoteTypeRow.id == ids[NoteTypeRow]).values(allow_duplicates=False)
    )


async def test_ac_wp101_a_note_saved_while_duplicates_are_turned_off_is_refused(
    shared: Shared,
) -> None:
    user_id, ids = await committed_note_type(shared)

    async def save_with_the_old_option() -> None:
        async with shared.begin() as session:
            await StudyRows(session, user_id, ids).add(NoteRow, allow_duplicates=True)

    async with shared() as session:
        await turn_duplicates_off(session, ids)
        saving = asyncio.create_task(save_with_the_old_option())
        await wait_until_blocked(shared, saving)
        await session.commit()

    with pytest.raises(DBAPIError) as raised:
        await saving
    assert violation_of(raised.value) == (FOREIGN_KEY, "fk_notes_note_type_id_note_types")


async def test_ac_wp101_duplicates_turned_off_while_a_note_is_saved_also_change_that_note(
    shared: Shared,
) -> None:
    user_id, ids = await committed_note_type(shared)
    same = {"checksum": b"1" * 32}

    async def turn_off() -> None:
        async with shared.begin() as session:
            await turn_duplicates_off(session, ids)

    async with shared() as session:
        await StudyRows(session, user_id, ids).add(NoteRow, allow_duplicates=True, **same)
        turning_off = asyncio.create_task(turn_off())
        await wait_until_blocked(shared, turning_off)
        await session.commit()
    await turning_off

    async with shared() as session:
        assert set(await session.scalars(select(NoteRow.allow_duplicates))) == {False}
        rows = StudyRows(session, user_id, ids)
        assert await rows.refusal(NoteRow, **same) == (UNIQUE, "notes_dupe_idx")


async def test_ac_wp101_a_user_is_never_created_without_the_starting_content(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def break_a_rule(session: AsyncSession, user_id: UUID) -> None:
        await session.execute(insert(NoteTypeRow).values(user_id=user_id, name="", kind="standard"))

    monkeypatch.setattr(accounts, "add_starting_content", break_a_rule)

    with pytest.raises(IntegrityError, match="ck_note_types_name"):
        await accounts.create_user(session_factory, utc_now, USERNAME, "UTC", PLANTED)
    assert not await accounts.has_user(session_factory)
