"""SQLAlchemy models of the shared atlas."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

Json = JSON().with_variant(JSONB, "postgresql")
BigPk = BigInteger().with_variant(Integer, "sqlite")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), default=utcnow)


class App(Base):
    __tablename__ = "apps"

    package: Mapped[str] = mapped_column(String(255), primary_key=True)
    label: Mapped[str | None] = mapped_column(String(255))
    app_versions: Mapped[list[Any]] = mapped_column(Json, default=list)
    first_seen: Mapped[datetime] = _ts()
    last_seen: Mapped[datetime] = _ts()


class Screen(Base):
    __tablename__ = "screens"

    id: Mapped[int] = mapped_column(BigPk, primary_key=True, autoincrement=True)
    package: Mapped[str] = mapped_column(ForeignKey("apps.package"), index=True)
    activity: Mapped[str | None] = mapped_column(String(512))
    name: Mapped[str] = mapped_column(String(255), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    is_obstacle: Mapped[bool] = mapped_column(Boolean, default=False)
    # the app's main screen per an AI answer (task 18): sticky, never unset by
    # Atlas; AtlasStore.set_screen_home(id, False) clears a wrong flag
    is_home: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    thumbnail: Mapped[bytes | None] = mapped_column(LargeBinary)
    elements: Mapped[list[Any]] = mapped_column(Json, default=list)
    locales: Mapped[list[Any]] = mapped_column(Json, default=list)
    app_versions: Mapped[list[Any]] = mapped_column(Json, default=list)
    first_seen: Mapped[datetime] = _ts()
    last_seen: Mapped[datetime] = _ts()
    hits: Mapped[int] = mapped_column(Integer, default=0)


class ScreenFingerprint(Base):
    __tablename__ = "screen_fingerprints"

    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    screen_id: Mapped[int] = mapped_column(
        ForeignKey("screens.id", ondelete="CASCADE"), index=True
    )
    paths: Mapped[list[Any]] = mapped_column(Json, default=list)
    sparse: Mapped[bool] = mapped_column(Boolean, default=False)


class Policy(Base):
    __tablename__ = "policies"

    id: Mapped[int] = mapped_column(BigPk, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(16))
    goal: Mapped[str | None] = mapped_column(Text)
    screen_id: Mapped[int] = mapped_column(ForeignKey("screens.id", ondelete="CASCADE"))
    recipe: Mapped[list[Any]] = mapped_column(Json, default=list)
    completes_goal: Mapped[bool] = mapped_column(Boolean, default=False)
    # screen showing the goal reached (Atlas declares done only when it sees it);
    # one per policy, matched by screen id only (local state ignored)
    terminal_screen_id: Mapped[int | None] = mapped_column(
        ForeignKey("screens.id", ondelete="SET NULL")
    )
    # templates of the goal variables the screen is specific to (["{contact}"]):
    # replayed only when that instance is shown; [] = generic, always for globals
    instance_templates: Mapped[list[Any]] = mapped_column(Json, default=list)
    # [{"template", "selector" | null}]: the node showing each instance (task 16),
    # selector without text; instance_templates is kept in sync
    instance_nodes: Mapped[list[Any]] = mapped_column(Json, default=list)
    source: Mapped[str] = mapped_column(String(16), default="ai")
    success: Mapped[int] = mapped_column(Integer, default=0)
    failure: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    __table_args__ = (
        Index("ix_policies_lookup", "screen_id", "active"),
        # at most one active policy per (scope, goal, screen)
        Index(
            "uq_policies_active",
            "scope",
            text("coalesce(goal, '')"),
            "screen_id",
            unique=True,
            postgresql_where=text("active"),
            sqlite_where=text("active"),
        ),
    )


class Transition(Base):
    __tablename__ = "transitions"

    id: Mapped[int] = mapped_column(BigPk, primary_key=True, autoincrement=True)
    from_screen: Mapped[int] = mapped_column(
        ForeignKey("screens.id", ondelete="CASCADE")
    )
    to_screen: Mapped[int] = mapped_column(ForeignKey("screens.id", ondelete="CASCADE"))
    goal: Mapped[str] = mapped_column(Text, default="")
    action: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    action_hash: Mapped[str] = mapped_column(String(64))
    count: Mapped[int] = mapped_column(Integer, default=1)
    last_seen: Mapped[datetime] = _ts()

    __table_args__ = (
        UniqueConstraint(
            "from_screen", "to_screen", "goal", "action_hash", name="uq_transitions"
        ),
    )


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(255))
    goal: Mapped[str] = mapped_column(Text)
    variables: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="running")
    started_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # per-run inactivity timeout in seconds (None: AtlasConfig.run_timeout)
    timeout_s: Mapped[int | None] = mapped_column(Integer)


class RunStep(Base):
    __tablename__ = "run_steps"

    id: Mapped[int] = mapped_column(BigPk, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), index=True
    )
    idx: Mapped[int] = mapped_column(Integer)
    screen_id: Mapped[int | None] = mapped_column(
        ForeignKey("screens.id", ondelete="SET NULL")
    )
    policy_id: Mapped[int | None] = mapped_column(
        ForeignKey("policies.id", ondelete="SET NULL")
    )
    recipe_pos: Mapped[int | None] = mapped_column(Integer)
    action: Mapped[dict[str, Any] | None] = mapped_column(Json)
    source: Mapped[str | None] = mapped_column(String(32))
    executed: Mapped[bool | None] = mapped_column(Boolean)
    outcome_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _ts()


class Device(Base):
    """Profile of a phone (spec §5.10): no personal data beyond package names."""

    __tablename__ = "devices"

    device_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    model: Mapped[str | None] = mapped_column(String(255))
    manufacturer: Mapped[str | None] = mapped_column(String(255))
    android_version: Mapped[str | None] = mapped_column(String(64))
    locale: Mapped[str | None] = mapped_column(String(64))
    screen_w: Mapped[int | None] = mapped_column(Integer)
    screen_h: Mapped[int | None] = mapped_column(Integer)
    # launchable apps [{"package", "version"}]; NULL = unknown, [] = none
    apps: Mapped[list[Any] | None] = mapped_column(Json)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class AiCall(Base):
    """One navigator `decide` of a run (spec task 14): every text field is redacted
    with the run's Secret redactor before storage; never any screenshot bytes."""

    __tablename__ = "ai_calls"

    id: Mapped[int] = mapped_column(BigPk, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), index=True
    )
    step_idx: Mapped[int | None] = mapped_column(Integer)  # run step it led to
    created_at: Mapped[datetime] = _ts()
    model: Mapped[str | None] = mapped_column(String(255))
    hint: Mapped[str | None] = mapped_column(Text)
    request: Mapped[dict[str, Any]] = mapped_column(Json, default=dict)
    # [{"raw_response", "error", "latency_ms"}]
    attempts: Mapped[list[Any]] = mapped_column(Json, default=list)
    response: Mapped[dict[str, Any] | None] = mapped_column(Json)
    outcome: Mapped[str] = mapped_column(String(16))  # ok | invalid | error
    error: Mapped[str | None] = mapped_column(Text)
    total_latency_ms: Mapped[int | None] = mapped_column(Integer)
