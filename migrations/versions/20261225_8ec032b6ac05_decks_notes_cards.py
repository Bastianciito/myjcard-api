import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "8ec032b6ac05"
down_revision: str | Sequence[str] | None = "4c1f0b7e92ad"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONTROL = r"\u0001-\u001f\u007f-\u009f"
SPACE = r" \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
NAME_RULE = (
    "char_length(name::text) BETWEEN 1 AND 100 AND name::text IS NFC NORMALIZED "
    rf"AND name::text !~ '[{CONTROL}]|^[{SPACE}]|[{SPACE}]$'"
)
PARAMETERS_RULE = (
    '(parameters @? \'strict $ ? (@.type() == "array" && @.size() == 21 '
    '&& !(exists(@[*] ? (@.type() != "number"))))\') IS TRUE'
)

PRESET_NAME = "Predeterminado"
PRESET_OPTIONS = {
    "new_per_day": 20,
    "reviews_per_day": 200,
    "learning_steps": [60, 600],
    "relearning_steps": [600],
    "maximum_interval": 36500,
    "enable_fuzz": True,
    "bury_new": False,
    "bury_review": False,
    "bury_interday": False,
    "leech_threshold": 8,
    "leech_action": "tag_only",
    "autoplay_audio": True,
    "new_order": "sequential",
    "new_review_mix": "mix",
}
FORWARD = ("Carta 1", "{{Anverso}}", "{{FrontSide}}\n\n{{Reverso}}")
NOTE_TYPES = (
    ("Básica", "standard", ("Anverso", "Reverso"), (FORWARD,)),
    (
        "Básica + inversa",
        "standard",
        ("Anverso", "Reverso"),
        (FORWARD, ("Carta 2", "{{Reverso}}", "{{FrontSide}}\n\n{{Anverso}}")),
    ),
    (
        "Básica + inversa opcional",
        "standard",
        ("Anverso", "Reverso", "Inversa"),
        (
            ("Carta 1", "{{Anverso}}", "{{FrontSide}}\n\n{{Reverso}}\n\n{{Inversa}}"),
            (
                "Carta 2",
                "{{#Inversa}}{{Reverso}}{{/Inversa}}",
                "{{FrontSide}}\n\n{{Anverso}}\n\n{{Inversa}}",
            ),
        ),
    ),
    (
        "Cloze",
        "cloze",
        ("Texto", "Extra"),
        (("Carta 1", "{{cloze:Texto}}", "{{cloze:Texto}}\n\n{{Extra}}"),),
    ),
    (
        "Escucha",
        "standard",
        ("Audio", "Transcripción", "Significado"),
        (
            (
                "Carta 1",
                "{{Audio}}",
                "{{FrontSide}}\n\n{{Transcripción}}\n\n{{Significado}}",
            ),
        ),
    ),
)

users = sa.table("users", sa.column("id"), schema="app")
deck_presets = sa.table(
    "deck_presets",
    *map(sa.column, ("user_id", "name", "algorithm", "options", "desired_retention", "is_default")),
    schema="app",
)
note_types = sa.table(
    "note_types", *map(sa.column, ("id", "user_id", "name", "kind")), schema="app"
)
note_type_fields = sa.table(
    "note_type_fields", *map(sa.column, ("note_type_id", "ord", "name")), schema="app"
)
note_type_templates = sa.table(
    "note_type_templates",
    *map(sa.column, ("note_type_id", "ord", "name", "front", "back")),
    schema="app",
)


class Ltree(sa.types.UserDefinedType[str]):
    cache_ok = True

    def get_col_spec(self, **_: object) -> str:
        return "ltree"


def whole_number(lowest: int, highest: int) -> str:
    return f'@.type() == "number" && @.floor() == @ && @ >= {lowest} && @ <= {highest}'


def whole_number_option(option: str, lowest: int, highest: int) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        f"(options @? 'strict $.{option} ? ({whole_number(lowest, highest)})') IS TRUE",
        name=op.f(f"ck_deck_presets_{option}"),
    )


def steps_option(option: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        f'(options @? \'strict $.{option} ? (@.type() == "array" && @.size() <= 10 '
        f"&& !(exists(@[*] ? (!({whole_number(1, 31536000)})))))') IS TRUE",
        name=op.f(f"ck_deck_presets_{option}"),
    )


def add_starting_content() -> None:
    op.execute(
        deck_presets.insert().from_select(
            [column.name for column in deck_presets.columns],
            sa.select(
                users.c.id,
                sa.literal(PRESET_NAME),
                sa.literal("fsrs"),
                sa.cast(sa.literal(json.dumps(PRESET_OPTIONS)), postgresql.JSONB()),
                sa.literal(0.90),
                sa.true(),
            ),
        )
    )
    for name, kind, fields, templates in NOTE_TYPES:
        op.execute(
            note_types.insert().from_select(
                ["user_id", "name", "kind"],
                sa.select(users.c.id, sa.literal(name), sa.literal(kind)),
            )
        )
        for position, field in enumerate(fields):
            add_to_note_type(name, note_type_fields, position, field)
        for position, template in enumerate(templates):
            add_to_note_type(name, note_type_templates, position, *template)


def add_to_note_type(name: str, table: sa.TableClause, position: int, *texts: str) -> None:
    op.execute(
        table.insert().from_select(
            [column.name for column in table.columns],
            sa.select(
                note_types.c.id, sa.literal(position), *(sa.literal(text) for text in texts)
            ).where(note_types.c.name == name),
        )
    )


def upgrade() -> None:
    op.create_table(
        "deck_presets",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", postgresql.CITEXT(), nullable=False),
        sa.Column("algorithm", sa.Text(), nullable=False),
        sa.Column("options", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("desired_retention", sa.Double(), nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("active_param_set_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("algorithm IN ('fsrs', 'sm2')", name=op.f("ck_deck_presets_algorithm")),
        sa.CheckConstraint(
            NAME_RULE,
            name=op.f("ck_deck_presets_name"),
        ),
        steps_option("learning_steps"),
        whole_number_option("leech_threshold", 1, 9999),
        whole_number_option("maximum_interval", 1, 36500),
        whole_number_option("new_per_day", 0, 9999),
        steps_option("relearning_steps"),
        whole_number_option("reviews_per_day", 0, 9999),
        sa.CheckConstraint(
            "desired_retention BETWEEN 0.70 AND 0.99",
            name=op.f("ck_deck_presets_desired_retention"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app.users.id"],
            name=op.f("fk_deck_presets_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deck_presets")),
        sa.UniqueConstraint("user_id", "name", name=op.f("uq_deck_presets_user_id_name")),
        schema="app",
    )
    op.create_index(
        "uq_deck_presets_default",
        "deck_presets",
        ["user_id"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("is_default"),
    )
    op.create_table(
        "note_types",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", postgresql.CITEXT(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("css", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "allow_duplicates", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            NAME_RULE,
            name=op.f("ck_note_types_name"),
        ),
        sa.CheckConstraint("kind IN ('standard', 'cloze')", name=op.f("ck_note_types_kind")),
        sa.CheckConstraint("char_length(css) <= 20000", name=op.f("ck_note_types_css")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app.users.id"],
            name=op.f("fk_note_types_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_note_types")),
        sa.UniqueConstraint(
            "id", "allow_duplicates", name=op.f("uq_note_types_id_allow_duplicates")
        ),
        sa.UniqueConstraint("user_id", "name", name=op.f("uq_note_types_user_id_name")),
        schema="app",
    )
    op.create_table(
        "decks",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("preset_id", sa.Uuid(), nullable=False),
        sa.Column("name", postgresql.CITEXT(), nullable=False),
        sa.Column("path", Ltree(), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            NAME_RULE,
            name=op.f("ck_decks_name"),
        ),
        sa.CheckConstraint("name::text !~ '::|^:|:$'", name=op.f("ck_decks_name_colons")),
        sa.CheckConstraint(
            "nlevel(path) >= 1 AND ltree2text(subpath(path, -1)) = replace(id::text, '-', '')",
            name=op.f("ck_decks_path"),
        ),
        sa.CheckConstraint("nlevel(path) <= 10", name=op.f("ck_decks_depth")),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["app.decks.id"],
            name=op.f("fk_decks_parent_id_decks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["preset_id"],
            ["app.deck_presets.id"],
            name=op.f("fk_decks_preset_id_deck_presets"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["app.users.id"], name=op.f("fk_decks_user_id_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_decks")),
        sa.UniqueConstraint(
            "user_id",
            "parent_id",
            "name",
            name=op.f("uq_decks_user_id_parent_id_name"),
            postgresql_nulls_not_distinct=True,
        ),
        schema="app",
    )
    op.create_index(
        "decks_path_gist", "decks", ["path"], unique=False, schema="app", postgresql_using="gist"
    )
    op.create_table(
        "fsrs_param_sets",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("preset_id", sa.Uuid(), nullable=False),
        sa.Column("parameters", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("log_loss", sa.REAL(), nullable=True),
        sa.Column("review_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint(
            "status IN ('proposed', 'active', 'retired')", name=op.f("ck_fsrs_param_sets_status")
        ),
        sa.CheckConstraint(
            PARAMETERS_RULE,
            name=op.f("ck_fsrs_param_sets_parameters"),
        ),
        sa.CheckConstraint("review_count >= 0", name=op.f("ck_fsrs_param_sets_review_count")),
        sa.ForeignKeyConstraint(
            ["preset_id"],
            ["app.deck_presets.id"],
            name=op.f("fk_fsrs_param_sets_preset_id_deck_presets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fsrs_param_sets")),
        schema="app",
    )
    op.create_index(
        op.f("ix_fsrs_param_sets_preset_id"),
        "fsrs_param_sets",
        ["preset_id"],
        unique=False,
        schema="app",
    )
    op.create_table(
        "note_type_fields",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("note_type_id", sa.Uuid(), nullable=False),
        sa.Column("ord", sa.SmallInteger(), nullable=False),
        sa.Column("name", postgresql.CITEXT(), nullable=False),
        sa.CheckConstraint(
            NAME_RULE,
            name=op.f("ck_note_type_fields_name"),
        ),
        sa.CheckConstraint(
            "name::text !~ '[{}:]|^[#^/!&>=]' AND name::text <> 'FrontSide'",
            name=op.f("ck_note_type_fields_name_in_tags"),
        ),
        sa.CheckConstraint("ord BETWEEN 0 AND 49", name=op.f("ck_note_type_fields_ord")),
        sa.ForeignKeyConstraint(
            ["note_type_id"],
            ["app.note_types.id"],
            name=op.f("fk_note_type_fields_note_type_id_note_types"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_note_type_fields")),
        sa.UniqueConstraint(
            "note_type_id", "name", name=op.f("uq_note_type_fields_note_type_id_name")
        ),
        sa.UniqueConstraint(
            "note_type_id", "ord", name=op.f("uq_note_type_fields_note_type_id_ord")
        ),
        schema="app",
    )
    op.create_table(
        "note_type_templates",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("note_type_id", sa.Uuid(), nullable=False),
        sa.Column("ord", sa.SmallInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("front", sa.Text(), nullable=False),
        sa.Column("back", sa.Text(), nullable=False),
        sa.CheckConstraint(
            NAME_RULE,
            name=op.f("ck_note_type_templates_name"),
        ),
        sa.CheckConstraint(
            "char_length(back) <= 20000 AND back IS NFC NORMALIZED",
            name=op.f("ck_note_type_templates_back"),
        ),
        sa.CheckConstraint(
            "char_length(front) <= 20000 AND front IS NFC NORMALIZED",
            name=op.f("ck_note_type_templates_front"),
        ),
        sa.CheckConstraint("ord BETWEEN 0 AND 19", name=op.f("ck_note_type_templates_ord")),
        sa.ForeignKeyConstraint(
            ["note_type_id"],
            ["app.note_types.id"],
            name=op.f("fk_note_type_templates_note_type_id_note_types"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_note_type_templates")),
        sa.UniqueConstraint(
            "note_type_id", "ord", name=op.f("uq_note_type_templates_note_type_id_ord")
        ),
        schema="app",
    )
    op.create_table(
        "notes",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("note_type_id", sa.Uuid(), nullable=False),
        sa.Column("allow_duplicates", sa.Boolean(), nullable=False),
        sa.Column("fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "tags", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column("sort_field", sa.Text(), nullable=False),
        sa.Column("checksum", sa.LargeBinary(), nullable=False),
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple'::regconfig, sort_field)", persisted=True),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("jsonb_typeof(fields) = 'object'", name=op.f("ck_notes_fields")),
        sa.CheckConstraint("octet_length(checksum) = 32", name=op.f("ck_notes_checksum")),
        sa.ForeignKeyConstraint(
            ["note_type_id", "allow_duplicates"],
            ["app.note_types.id", "app.note_types.allow_duplicates"],
            name=op.f("fk_notes_note_type_id_note_types"),
            onupdate="CASCADE",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["app.users.id"], name=op.f("fk_notes_user_id_users"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notes")),
        schema="app",
    )
    op.create_index(
        op.f("ix_notes_note_type_id"), "notes", ["note_type_id"], unique=False, schema="app"
    )
    op.create_index(
        "notes_dupe_idx",
        "notes",
        ["user_id", "note_type_id", "checksum"],
        unique=True,
        schema="app",
        postgresql_where=sa.text("NOT allow_duplicates"),
    )
    op.create_index(
        "notes_search_gin",
        "notes",
        ["search_tsv"],
        unique=False,
        schema="app",
        postgresql_using="gin",
    )
    op.create_index(
        "notes_sort_trgm",
        "notes",
        ["sort_field"],
        unique=False,
        schema="app",
        postgresql_using="gin",
        postgresql_ops={"sort_field": "gin_trgm_ops"},
    )
    op.create_index(
        "notes_tags_gin", "notes", ["tags"], unique=False, schema="app", postgresql_using="gin"
    )
    op.create_table(
        "cards",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("note_id", sa.Uuid(), nullable=False),
        sa.Column("deck_id", sa.Uuid(), nullable=False),
        sa.Column("template_id", sa.Uuid(), nullable=False),
        sa.Column("ord", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("state", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("due", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stability", sa.Double(), nullable=True),
        sa.Column("difficulty", sa.Double(), nullable=True),
        sa.Column("ease_factor", sa.Integer(), nullable=True),
        sa.Column("interval_days", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("step", sa.SmallInteger(), nullable=True),
        sa.Column("reps", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("lapses", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_review", sa.DateTime(timezone=True), nullable=True),
        sa.Column("new_position", sa.Integer(), nullable=False),
        sa.Column("suspended", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("buried_until", sa.Date(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.CheckConstraint(
            "stability > 0 AND stability < 'Infinity'::double precision",
            name=op.f("ck_cards_stability"),
        ),
        sa.CheckConstraint(
            "(state IN (1, 3)) = (step IS NOT NULL) AND coalesce(step, 0) >= 0",
            name=op.f("ck_cards_step"),
        ),
        sa.CheckConstraint("difficulty BETWEEN 1 AND 10", name=op.f("ck_cards_difficulty")),
        sa.CheckConstraint("ease_factor > 0", name=op.f("ck_cards_ease_factor")),
        sa.CheckConstraint(
            "interval_days >= 0 AND reps >= 0 AND lapses >= 0", name=op.f("ck_cards_counters")
        ),
        sa.CheckConstraint("ord BETWEEN 0 AND 999", name=op.f("ck_cards_ord")),
        sa.CheckConstraint(
            "state <> 0 OR num_nonnulls(due, stability, difficulty, last_review) = 0",
            name=op.f("ck_cards_new"),
        ),
        sa.CheckConstraint(
            "state = 0 OR num_nulls(due, last_review) = 0", name=op.f("ck_cards_studied")
        ),
        sa.CheckConstraint("state BETWEEN 0 AND 3", name=op.f("ck_cards_state")),
        sa.ForeignKeyConstraint(
            ["deck_id"], ["app.decks.id"], name=op.f("fk_cards_deck_id_decks"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["note_id"], ["app.notes.id"], name=op.f("fk_cards_note_id_notes"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["app.note_type_templates.id"],
            name=op.f("fk_cards_template_id_note_type_templates"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cards")),
        sa.UniqueConstraint(
            "note_id", "template_id", "ord", name=op.f("uq_cards_note_id_template_id_ord")
        ),
        schema="app",
    )
    op.create_index("cards_deck_idx", "cards", ["deck_id"], unique=False, schema="app")
    op.create_index(
        "cards_due_idx",
        "cards",
        ["deck_id", "state", "due"],
        unique=False,
        schema="app",
        postgresql_where=sa.text("NOT suspended"),
    )
    op.create_index(
        "cards_new_idx",
        "cards",
        ["deck_id", "new_position"],
        unique=False,
        schema="app",
        postgresql_where=sa.text("state = 0 AND NOT suspended"),
    )
    op.create_index(
        op.f("ix_cards_template_id"), "cards", ["template_id"], unique=False, schema="app"
    )
    op.create_table(
        "review_logs",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("card_id", sa.Uuid(), nullable=False),
        sa.Column("client_review_id", sa.Uuid(), nullable=False),
        sa.Column("rating", sa.SmallInteger(), nullable=False),
        sa.Column("state_before", sa.SmallInteger(), nullable=False),
        sa.Column("snapshot_before", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "jsonb_typeof(snapshot_before) = 'object'", name=op.f("ck_review_logs_snapshot_before")
        ),
        sa.CheckConstraint("duration_ms >= 0", name=op.f("ck_review_logs_duration_ms")),
        sa.CheckConstraint("rating BETWEEN 1 AND 4", name=op.f("ck_review_logs_rating")),
        sa.CheckConstraint(
            "state_before BETWEEN 0 AND 3", name=op.f("ck_review_logs_state_before")
        ),
        sa.ForeignKeyConstraint(
            ["card_id"],
            ["app.cards.id"],
            name=op.f("fk_review_logs_card_id_cards"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app.users.id"],
            name=op.f("fk_review_logs_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_logs")),
        schema="app",
    )
    op.create_index(
        "review_logs_card_idx",
        "review_logs",
        ["card_id", "reviewed_at"],
        unique=False,
        schema="app",
    )
    op.create_index(
        "review_logs_client_idx",
        "review_logs",
        ["user_id", "client_review_id"],
        unique=True,
        schema="app",
    )
    op.create_index(
        "review_logs_time_idx",
        "review_logs",
        ["user_id", "reviewed_at"],
        unique=False,
        schema="app",
    )
    op.create_foreign_key(
        op.f("fk_deck_presets_active_param_set_id_fsrs_param_sets"),
        "deck_presets",
        "fsrs_param_sets",
        ["active_param_set_id"],
        ["id"],
        source_schema="app",
        referent_schema="app",
        ondelete="RESTRICT",
    )
    add_starting_content()


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_deck_presets_active_param_set_id_fsrs_param_sets"), "deck_presets", schema="app"
    )
    for table in (
        "review_logs",
        "cards",
        "notes",
        "note_type_templates",
        "note_type_fields",
        "note_types",
        "decks",
        "fsrs_param_sets",
        "deck_presets",
    ):
        op.drop_table(table, schema="app")
