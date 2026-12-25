from datetime import datetime
from ipaddress import IPv4Address, IPv6Address
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, LargeBinary, Text, text
from sqlalchemy.dialects.postgresql import CITEXT, INET
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import SmallInteger

from app.infra.db.base import Base

NEW_ID = text("uuidv7()")


class UserRow(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("day_start_hour BETWEEN 0 AND 23", name="day_start_hour"),
        CheckConstraint("char_length(username::text) BETWEEN 1 AND 64", name="username"),
        Index("uq_users_only_one", text("(true)"), unique=True),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    username: Mapped[str] = mapped_column(CITEXT(), unique=True)
    password_hash: Mapped[str] = mapped_column(Text())
    timezone: Mapped[str] = mapped_column(Text())
    day_start_hour: Mapped[int] = mapped_column(SmallInteger(), server_default=text("4"))


class SessionRow(Base):
    __tablename__ = "sessions"
    __table_args__ = (CheckConstraint("octet_length(id_sha256) = 32", name="id_sha256"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("app.users.id", ondelete="CASCADE"), index=True
    )
    id_sha256: Mapped[bytes] = mapped_column(LargeBinary(), unique=True)
    user_agent: Mapped[str | None] = mapped_column(Text())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuditRow(Base):
    __tablename__ = "audit_log"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=NEW_ID)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("app.users.id", ondelete="SET NULL"))
    event: Mapped[str] = mapped_column(Text())
    ip: Mapped[IPv4Address | IPv6Address | None] = mapped_column(INET())
    user_agent: Mapped[str | None] = mapped_column(Text())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
