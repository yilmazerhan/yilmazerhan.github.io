import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy import String, Boolean, DateTime, ForeignKey, Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func
from app.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        SAEnum("superadmin", "team_manager", "user", name="user_role"),
        nullable=False,
        default="user",
    )
    team_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("teams.id", ondelete="SET NULL"), nullable=True
    )
    preferred_language: Mapped[str] = mapped_column(String(5), nullable=False, default="tr")
    preferred_theme: Mapped[str] = mapped_column(
        SAEnum("light", "dark", name="theme_preference"), nullable=False, default="light"
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    team: Mapped[Optional["Team"]] = relationship("Team", back_populates="members", foreign_keys=[team_id])
    # Many-to-many: all teams this user belongs to (via user_teams junction).
    # No lazy="selectin" — use selectinload(User.all_teams) explicitly when needed.
    # Auto-loading via selectin caused MissingGreenlet errors (sync of back_populates
    # tried to lazy-load Team.all_members in async context).
    all_teams: Mapped[list["Team"]] = relationship(
        "Team",
        secondary="user_teams",
        back_populates="all_members",
    )
    # passive_deletes=True: these children have NOT NULL user_id with ON DELETE CASCADE
    # at the DB level, so defer deletion to the database. Without it, a hard delete
    # makes the ORM try to NULL the FK first, violating the NOT NULL constraint.
    permission_overrides: Mapped[list["PermissionOverride"]] = relationship(
        "PermissionOverride", back_populates="user", foreign_keys="PermissionOverride.user_id",
        passive_deletes=True,
    )
    work_logs: Mapped[list["WorkLog"]] = relationship("WorkLog", back_populates="user", passive_deletes=True)
    assigned_tasks: Mapped[list["Task"]] = relationship("Task", back_populates="assignee", foreign_keys="Task.assignee_id")
    refresh_tokens: Mapped[list["RefreshToken"]] = relationship("RefreshToken", back_populates="user", passive_deletes=True)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user: Mapped["User"] = relationship("User", back_populates="refresh_tokens")


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # "activation" (account e-mail verification) or "reset" (forgotten password).
    # Each endpoint accepts only its own kind; a reset link must never activate
    # a deactivated account.
    purpose: Mapped[str] = mapped_column(String(20), nullable=False, default="reset", server_default="reset")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
