from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('resident', 'admin')", name="ck_users_role"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Invitation(Base):
    __tablename__ = "invitations"
    __table_args__ = (CheckConstraint("role = 'resident'", name="ck_invitations_role"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    invited_by_user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    role: Mapped[str] = mapped_column(String(16), default="resident")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (CheckConstraint("kind IN ('browser', 'native')", name="ck_auth_sessions_kind"),)

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StationSession(Base):
    """Canonical catalog row for one recorded session; media stays in the session directory."""

    __tablename__ = "station_sessions"
    __table_args__ = (
        CheckConstraint(
            "recording_status IN ('recording', 'completed', 'completed_with_errors', 'interrupted', 'unknown')",
            name="ck_station_sessions_recording_status",
        ),
        CheckConstraint(
            "analysis_status IN ('pending', 'processing', 'complete', 'failed', 'unknown')",
            name="ck_station_sessions_analysis_status",
        ),
    )

    # The session directory name, used unchanged in every /sessions/{session_id} URL.
    id: Mapped[str] = mapped_column(String(255), primary_key=True)
    # NULL means a legacy session with no verified owner: visible to administrators only.
    owner_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True)
    session_label: Mapped[str | None] = mapped_column(String(500))
    station_id: Mapped[str | None] = mapped_column(String(255))
    recording_status: Mapped[str] = mapped_column(String(32), default="unknown")
    analysis_status: Mapped[str] = mapped_column(String(16), default="unknown")
    side_available: Mapped[bool] = mapped_column(Boolean, default=False)
    rear_available: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
