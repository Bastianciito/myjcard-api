import configparser
import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.config import SettingsError
from app.infra.db.base import NAMING_CONVENTION, SCHEMA, Base
from app.infra.db.engine import (
    LOCK_TIMEOUT_STATEMENT,
    MAX_OVERFLOW,
    POOL_SIZE,
    create_app_engine,
    create_migration_engine,
)
from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, MetaData, Table
from sqlalchemy.schema import CreateIndex, CreateTable

from tests.support.comments import python_findings

REPO_ROOT = Path(__file__).resolve().parents[2]
REVISION_FILE = re.compile(r"^\d{8}_[0-9a-f]{12}_[a-z0-9_]+\.py$")
URL = "postgresql+asyncpg://myjcard_owner:dev_owner@127.0.0.1:5432/myjcard"


def config() -> Config:
    return Config(str(REPO_ROOT / "alembic.ini"))


def test_ac8_alembic_ini_has_no_database_url_and_the_file_template() -> None:
    parser = configparser.RawConfigParser()
    parser.read(REPO_ROOT / "alembic.ini")

    assert not parser.has_option("alembic", "sqlalchemy.url")
    assert parser.get("alembic", "script_location") == "%(here)s/migrations"
    assert parser.get("alembic", "file_template") == (
        "%%(year)d%%(month).2d%%(day).2d_%%(rev)s_%%(slug)s"
    )
    assert parser.get("alembic", "timezone") == "UTC"


def test_ac8_there_is_exactly_one_head() -> None:
    assert len(ScriptDirectory.from_config(config()).get_heads()) == 1


def test_ac8_baseline_revision_is_empty_and_first() -> None:
    script = ScriptDirectory.from_config(config())
    [base] = script.get_bases()
    revision = script.get_revision(base)

    assert revision is not None
    assert revision.down_revision is None
    assert revision.doc == ""
    source = Path(revision.path).read_text()
    assert "def upgrade() -> None:\n    pass" in source
    assert "def downgrade() -> None:\n    pass" in source


def test_ac8_revision_files_follow_the_file_template() -> None:
    names = [path.name for path in (REPO_ROOT / "migrations" / "versions").glob("*.py")]

    assert names
    assert [name for name in names if not REVISION_FILE.match(name)] == []


def test_ac8_metadata_uses_schema_app_and_the_naming_convention() -> None:
    assert Base.metadata.schema == SCHEMA == "app"
    assert dict(Base.metadata.naming_convention).items() >= NAMING_CONVENTION.items()


def test_ac8_naming_convention_produces_stable_names() -> None:
    metadata = MetaData(schema=SCHEMA, naming_convention=NAMING_CONVENTION)
    Table("decks", metadata, Column("id", Integer, primary_key=True))
    notes = Table(
        "notes",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("deck_id", Integer, ForeignKey("app.decks.id"), unique=True),
        Column("position", Integer),
        CheckConstraint("position >= 0", name="position_positive"),
    )
    index = Index(None, notes.c.deck_id, notes.c.position)

    ddl = str(CreateTable(notes)) + str(CreateIndex(index))

    for name in (
        "pk_notes",
        "uq_notes_deck_id",
        "fk_notes_deck_id_decks",
        "ck_notes_position_positive",
        "ix_notes_deck_id_position",
    ):
        assert name in ddl


def test_ac8_revision_template_renders_comment_free_files(
    tmp_path: Path, isolated_environment: Path
) -> None:
    alembic_cfg = config()
    alembic_cfg.set_main_option("version_locations", str(tmp_path))

    script = command.revision(
        alembic_cfg, message="Add decks", head="head", version_path=str(tmp_path)
    )

    assert script is not None
    assert not isinstance(script, list)
    path = Path(script.path)
    assert REVISION_FILE.match(path.name)
    assert path.name.endswith("_add_decks.py")
    assert python_findings(path.name, path.read_text()) == []


def test_ac8_env_py_takes_the_url_only_from_the_migrations_variable(
    isolated_environment: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MYJCARD_ENV", "local")
    monkeypatch.setenv("MYJCARD_DATABASE_URL", URL)

    with pytest.raises(SettingsError, match="MYJCARD_MIGRATIONS_DATABASE_URL"):
        command.upgrade(config(), "head")


def test_ac8_lock_timeout_is_five_seconds() -> None:
    assert LOCK_TIMEOUT_STATEMENT == "SET LOCAL lock_timeout = '5s'"


def test_ac8_migration_engine_uses_asyncpg_without_pooling() -> None:
    engine = create_migration_engine(URL)

    assert engine.dialect.driver == "asyncpg"
    assert type(engine.pool).__name__ == "NullPool"
    assert engine.sync_engine.hide_parameters is True


def test_ac13_app_engine_hides_bound_parameters_and_sizes_its_pool() -> None:
    engine = create_app_engine(URL)

    assert engine.sync_engine.hide_parameters is True
    assert engine.pool.size() == POOL_SIZE == 10  # type: ignore[attr-defined]
    assert MAX_OVERFLOW == 5
