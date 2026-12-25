from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "4c1f0b7e92ad"
down_revision: str | Sequence[str] | None = "85f9418ffd0c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("username", postgresql.CITEXT(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("timezone", sa.Text(), nullable=False),
        sa.Column("day_start_hour", sa.SmallInteger(), server_default=sa.text("4"), nullable=False),
        sa.CheckConstraint("char_length(username::text) BETWEEN 1 AND 64", name="username"),
        sa.CheckConstraint("day_start_hour BETWEEN 0 AND 23", name="day_start_hour"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
        schema="app",
    )
    op.create_index("uq_users_only_one", "users", [sa.text("(true)")], unique=True, schema="app")
    op.create_table(
        "sessions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("id_sha256", sa.LargeBinary(), nullable=False),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("octet_length(id_sha256) = 32", name="id_sha256"),
        sa.ForeignKeyConstraint(["user_id"], ["app.users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id_sha256"),
        schema="app",
    )
    op.create_index(None, "sessions", ["user_id"], schema="app")
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("ip", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["app.users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        schema="app",
    )
    op.create_index(None, "audit_log", ["created_at"], schema="app")


def downgrade() -> None:
    op.drop_table("audit_log", schema="app")
    op.drop_table("sessions", schema="app")
    op.drop_table("users", schema="app")
