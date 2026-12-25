from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    REAL,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.infra.db.base import Base
from app.infra.db.checks import check_integer_option, check_name, check_steps_option
from app.infra.db.ltree import Ltree
from app.infra.db.models import NEW_ID, UserRow

NOW = text("now()")
FIRST_VERSION = text("1")
NONE_YET = text("0")
OWNER = UserRow.id


class DeckPresetRow(Base):
    __tablename__ = "deck_presets"
    __table_args__ = (
        UniqueConstraint("user_id", "name"),
        Index(
            "uq_deck_presets_default", "user_id", unique=True, postgresql_where=text("is_default")
        ),
        check_name(),
        CheckConstraint("algorithm IN ('fsrs', 'sm2')", name="algorithm"),
        CheckConstraint("desired_retention BETWEEN 0.70 AND 0.99", name="desired_retention"),
        check_integer_option("new_per_day", 0, 9999),
        check_integer_option("reviews_per_day", 0, 9999),
        check_steps_option("learning_steps"),
        check_steps_option("relearning_steps"),
        check_integer_option("maximum_interval", 1, 36500),
        check_integer_option("leech_threshold", 1, 9999),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(OWNER, ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(CITEXT())
    algorithm: Mapped[str] = mapped_column(Text())
    options: Mapped[dict[str, object]] = mapped_column(JSONB())
    desired_retention: Mapped[float] = mapped_column(Double())
    is_default: Mapped[bool] = mapped_column(server_default=text("false"))
    active_param_set_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("app.fsrs_param_sets.id", ondelete="RESTRICT", use_alter=True)
    )
    version: Mapped[int] = mapped_column(Integer(), server_default=FIRST_VERSION)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class FsrsParamSetRow(Base):
    __tablename__ = "fsrs_param_sets"
    __table_args__ = (
        CheckConstraint(
            '(parameters @? \'strict $ ? (@.type() == "array" && @.size() == 21 '
            '&& !(exists(@[*] ? (@.type() != "number"))))\') IS TRUE',
            name="parameters",
        ),
        CheckConstraint("status IN ('proposed', 'active', 'retired')", name="status"),
        CheckConstraint("review_count >= 0", name="review_count"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    preset_id: Mapped[UUID] = mapped_column(
        ForeignKey(DeckPresetRow.id, ondelete="CASCADE"), index=True
    )
    parameters: Mapped[list[float]] = mapped_column(JSONB())
    status: Mapped[str] = mapped_column(Text())
    log_loss: Mapped[float | None] = mapped_column(REAL())
    review_count: Mapped[int] = mapped_column(Integer(), server_default=NONE_YET)


class DeckRow(Base):
    __tablename__ = "decks"
    __table_args__ = (
        UniqueConstraint("user_id", "parent_id", "name", postgresql_nulls_not_distinct=True),
        Index("decks_path_gist", "path", postgresql_using="gist"),
        check_name(),
        CheckConstraint("name::text !~ '::|^:|:$'", name="name_colons"),
        CheckConstraint(
            "nlevel(path) >= 1 AND ltree2text(subpath(path, -1)) = replace(id::text, '-', '')",
            name="path",
        ),
        CheckConstraint("nlevel(path) <= 10", name="depth"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(OWNER, ondelete="RESTRICT"))
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("app.decks.id", ondelete="CASCADE"))
    preset_id: Mapped[UUID] = mapped_column(ForeignKey(DeckPresetRow.id, ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(CITEXT())
    path: Mapped[str] = mapped_column(Ltree())
    version: Mapped[int] = mapped_column(Integer(), server_default=FIRST_VERSION)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class NoteTypeRow(Base):
    __tablename__ = "note_types"
    __table_args__ = (
        UniqueConstraint("user_id", "name"),
        UniqueConstraint("id", "allow_duplicates"),
        check_name(),
        CheckConstraint("kind IN ('standard', 'cloze')", name="kind"),
        CheckConstraint("char_length(css) <= 20000", name="css"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(OWNER, ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(CITEXT())
    kind: Mapped[str] = mapped_column(Text())
    css: Mapped[str] = mapped_column(Text(), server_default=text("''"))
    allow_duplicates: Mapped[bool] = mapped_column(server_default=text("false"))
    version: Mapped[int] = mapped_column(Integer(), server_default=FIRST_VERSION)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class NoteTypeFieldRow(Base):
    __tablename__ = "note_type_fields"
    __table_args__ = (
        UniqueConstraint("note_type_id", "ord"),
        UniqueConstraint("note_type_id", "name"),
        check_name(),
        CheckConstraint(
            "name::text !~ '[{}:]|^[#^/!&>=]' AND name::text <> 'FrontSide'", name="name_in_tags"
        ),
        CheckConstraint("ord BETWEEN 0 AND 49", name="ord"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    note_type_id: Mapped[UUID] = mapped_column(ForeignKey(NoteTypeRow.id, ondelete="CASCADE"))
    ord: Mapped[int] = mapped_column(SmallInteger())
    name: Mapped[str] = mapped_column(CITEXT())


class NoteTypeTemplateRow(Base):
    __tablename__ = "note_type_templates"
    __table_args__ = (
        UniqueConstraint("note_type_id", "ord"),
        check_name(),
        CheckConstraint("ord BETWEEN 0 AND 19", name="ord"),
        CheckConstraint("char_length(front) <= 20000 AND front IS NFC NORMALIZED", name="front"),
        CheckConstraint("char_length(back) <= 20000 AND back IS NFC NORMALIZED", name="back"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    note_type_id: Mapped[UUID] = mapped_column(ForeignKey(NoteTypeRow.id, ondelete="CASCADE"))
    ord: Mapped[int] = mapped_column(SmallInteger())
    name: Mapped[str] = mapped_column(Text())
    front: Mapped[str] = mapped_column(Text())
    back: Mapped[str] = mapped_column(Text())


class NoteRow(Base):
    __tablename__ = "notes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["note_type_id", "allow_duplicates"],
            [NoteTypeRow.id, NoteTypeRow.allow_duplicates],
            onupdate="CASCADE",
            ondelete="RESTRICT",
        ),
        CheckConstraint("jsonb_typeof(fields) = 'object'", name="fields"),
        CheckConstraint("octet_length(checksum) = 32", name="checksum"),
        Index(
            "notes_dupe_idx",
            "user_id",
            "note_type_id",
            "checksum",
            unique=True,
            postgresql_where=text("NOT allow_duplicates"),
        ),
        Index("notes_search_gin", "search_tsv", postgresql_using="gin"),
        Index(
            "notes_sort_trgm",
            "sort_field",
            postgresql_using="gin",
            postgresql_ops={"sort_field": "gin_trgm_ops"},
        ),
        Index("notes_tags_gin", "tags", postgresql_using="gin"),
        Index(None, "note_type_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(OWNER, ondelete="RESTRICT"))
    note_type_id: Mapped[UUID]
    allow_duplicates: Mapped[bool]
    fields: Mapped[dict[str, str]] = mapped_column(JSONB())
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text()), server_default=text("'{}'"))
    sort_field: Mapped[str] = mapped_column(Text())
    checksum: Mapped[bytes] = mapped_column(LargeBinary())
    search_tsv: Mapped[str] = mapped_column(
        TSVECTOR(), Computed("to_tsvector('simple'::regconfig, sort_field)", persisted=True)
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)
    version: Mapped[int] = mapped_column(Integer(), server_default=FIRST_VERSION)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=NOW)


class CardRow(Base):
    __tablename__ = "cards"
    __table_args__ = (
        UniqueConstraint("note_id", "template_id", "ord"),
        CheckConstraint("ord BETWEEN 0 AND 999", name="ord"),
        CheckConstraint("state BETWEEN 0 AND 3", name="state"),
        CheckConstraint(
            "stability > 0 AND stability < 'Infinity'::double precision", name="stability"
        ),
        CheckConstraint("difficulty BETWEEN 1 AND 10", name="difficulty"),
        CheckConstraint(
            "state <> 0 OR num_nonnulls(due, stability, difficulty, last_review) = 0", name="new"
        ),
        CheckConstraint("state = 0 OR num_nulls(due, last_review) = 0", name="studied"),
        CheckConstraint(
            "(state IN (1, 3)) = (step IS NOT NULL) AND coalesce(step, 0) >= 0", name="step"
        ),
        CheckConstraint("ease_factor > 0", name="ease_factor"),
        CheckConstraint("interval_days >= 0 AND reps >= 0 AND lapses >= 0", name="counters"),
        Index("cards_due_idx", "deck_id", "state", "due", postgresql_where=text("NOT suspended")),
        Index(
            "cards_new_idx",
            "deck_id",
            "new_position",
            postgresql_where=text("state = 0 AND NOT suspended"),
        ),
        Index("cards_deck_idx", "deck_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    note_id: Mapped[UUID] = mapped_column(ForeignKey(NoteRow.id, ondelete="CASCADE"))
    deck_id: Mapped[UUID] = mapped_column(ForeignKey(DeckRow.id, ondelete="RESTRICT"))
    template_id: Mapped[UUID] = mapped_column(
        ForeignKey(NoteTypeTemplateRow.id, ondelete="RESTRICT"), index=True
    )
    ord: Mapped[int] = mapped_column(SmallInteger(), server_default=text("0"))
    state: Mapped[int] = mapped_column(SmallInteger(), server_default=text("0"))
    due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stability: Mapped[float | None] = mapped_column(Double())
    difficulty: Mapped[float | None] = mapped_column(Double())
    ease_factor: Mapped[int | None] = mapped_column(Integer())
    interval_days: Mapped[int] = mapped_column(Integer(), server_default=NONE_YET)
    step: Mapped[int | None] = mapped_column(SmallInteger())
    reps: Mapped[int] = mapped_column(Integer(), server_default=NONE_YET)
    lapses: Mapped[int] = mapped_column(Integer(), server_default=NONE_YET)
    last_review: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    new_position: Mapped[int] = mapped_column(Integer())
    suspended: Mapped[bool] = mapped_column(server_default=text("false"))
    buried_until: Mapped[date | None] = mapped_column(Date())
    version: Mapped[int] = mapped_column(Integer(), server_default=FIRST_VERSION)


class ReviewLogRow(Base):
    __tablename__ = "review_logs"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 4", name="rating"),
        CheckConstraint("state_before BETWEEN 0 AND 3", name="state_before"),
        CheckConstraint("jsonb_typeof(snapshot_before) = 'object'", name="snapshot_before"),
        CheckConstraint("duration_ms >= 0", name="duration_ms"),
        Index("review_logs_client_idx", "user_id", "client_review_id", unique=True),
        Index("review_logs_time_idx", "user_id", "reviewed_at"),
        Index("review_logs_card_idx", "card_id", "reviewed_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(OWNER, ondelete="RESTRICT"))
    card_id: Mapped[UUID] = mapped_column(ForeignKey(CardRow.id, ondelete="CASCADE"))
    client_review_id: Mapped[UUID]
    rating: Mapped[int] = mapped_column(SmallInteger())
    state_before: Mapped[int] = mapped_column(SmallInteger())
    snapshot_before: Mapped[dict[str, object]] = mapped_column(JSONB())
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int] = mapped_column(Integer())
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
