"""Shared atlas store: screens, policies, transitions, runs. SQLite (tests) or PostgreSQL."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import imagehash
from alembic import command
from alembic.config import Config
from sqlalchemy import (
    Engine,
    Select,
    and_,
    create_engine,
    delete,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from adb_atlas.contract import DeviceInfo, Selector
from adb_atlas.instance import InstanceNode, NodeLike, merge_nodes, templates_of
from adb_atlas.knowledge.models import (
    AiCall,
    App,
    Base,
    Device,
    Policy,
    Run,
    RunStep,
    Screen,
    ScreenFingerprint,
    Transition,
    utcnow,
)
from adb_atlas.recipe import RecipeStep, step_signatures
from adb_atlas.screen.fingerprint import Fingerprint, similarity

CHANNEL = "atlas_events"
PHASH_MAX_DISTANCE = 6


@dataclass(frozen=True)
class ScreenRecord:
    id: int
    package: str
    activity: str | None
    name: str
    description: str
    is_obstacle: bool
    # the app's main screen per an AI answer (task 18); sticky
    is_home: bool = False
    hits: int = 0


@dataclass(frozen=True)
class SideEffectSteps:
    """Goal steps graph navigation must never replay (read from goal policies)."""

    final: frozenset[tuple[int, str]] = frozenset()  # (screen, step signature)
    submits: frozenset[tuple[int, str]] = frozenset()  # tap after a type_text
    terminals: frozenset[int] = frozenset()  # screens proving a goal reached
    # recipe screens of goal policies specific to a variable instance
    instance_screens: frozenset[int] = frozenset()


@dataclass(frozen=True)
class PolicyRecord:
    id: int
    scope: str
    goal: str | None
    screen_id: int
    recipe: list[RecipeStep]
    completes_goal: bool
    success: int
    failure: int
    consecutive_failures: int
    active: bool
    terminal_screen_id: int | None = None
    # goal variables the screen is specific to; () = generic (task 15)
    instance_templates: tuple[str, ...] = ()
    # the node showing each of them (selector None: whole-screen rule, task 16)
    instance_nodes: tuple[InstanceNode, ...] = ()


def upgrade(db_url: str) -> None:
    """Run `alembic upgrade head` against db_url (works from an installed package)."""
    cfg = Config()
    cfg.set_main_option(
        "script_location", str(Path(__file__).resolve().parent.parent / "migrations")
    )
    cfg.attributes["db_url"] = db_url
    command.upgrade(cfg, "head")


def _screen_record(row: Screen) -> ScreenRecord:
    return ScreenRecord(
        id=row.id,
        package=row.package,
        activity=row.activity,
        name=row.name,
        description=row.description,
        is_obstacle=row.is_obstacle,
        is_home=bool(row.is_home),
        hits=row.hits or 0,
    )


def _instance_nodes(row: Policy) -> list[InstanceNode]:
    """Stored nodes; a template without node (older row) is never dropped."""
    nodes = [InstanceNode.model_validate(n) for n in row.instance_nodes or ()]
    return merge_nodes(row.instance_templates or (), nodes)


def _instance_columns(nodes: Iterable[NodeLike]) -> dict[str, Any]:
    merged = merge_nodes(nodes)
    return {
        "instance_nodes": [n.model_dump(mode="json") for n in merged],
        "instance_templates": templates_of(merged),
    }


def _policy_record(row: Policy) -> PolicyRecord:
    nodes = _instance_nodes(row)
    return PolicyRecord(
        id=row.id,
        scope=row.scope,
        goal=row.goal,
        screen_id=row.screen_id,
        recipe=[RecipeStep.model_validate(step) for step in row.recipe],
        completes_goal=row.completes_goal,
        success=row.success,
        failure=row.failure,
        consecutive_failures=row.consecutive_failures,
        active=row.active,
        terminal_screen_id=row.terminal_screen_id,
        instance_templates=tuple(templates_of(nodes)),
        instance_nodes=tuple(nodes),
    )


# upper bound applied to a stored runs.timeout_s (start_run allows 7 days)
_MAX_TIMEOUT_S = 366 * 86400


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def _merge(values: list[Any], new: str | None) -> list[Any]:
    if new is None or new in values:
        return list(values)
    return [*values, new]


_DEVICE_STRINGS = {
    "model": 255,
    "manufacturer": 255,
    "android_version": 64,
    "locale": 64,
}


def _merge_apps(old: list[dict[str, Any]], info: DeviceInfo) -> list[dict[str, Any]]:
    """New app list (sorted, deduped), keeping versions/system flags already known."""
    known = {a["package"]: a for a in old}
    merged: dict[str, dict[str, Any]] = {}
    for app in info.apps or []:
        prev = merged.get(app.package) or known.get(app.package) or {}
        entry: dict[str, Any] = {
            "package": app.package,
            "version": app.version or prev.get("version"),
        }
        system = app.system if app.system is not None else prev.get("system")
        if system is not None:
            entry["system"] = system
        merged[app.package] = entry
    return [merged[pkg] for pkg in sorted(merged)]


def _action_hash(action: RecipeStep) -> str:
    # `need` (task 17) is metadata of a step, not its identity: hashes stay stable;
    # `cold` (task 18) counts only when set, so older warm steps keep their hash
    exclude = {"need"} if action.cold else {"need", "cold"}
    if action.adjust is None:  # task 22: older steps keep their hash
        exclude.add("adjust")
    blob = json.dumps(
        action.model_dump(mode="json", exclude=exclude),
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def _phash_digest(fp: Fingerprint) -> str | None:
    for path in fp.paths:
        if path.startswith("phash:"):
            return path[len("phash:") :]
    return None


# every stored form of a screen looks at least this much like all the others
MIN_VARIANT_SIMILARITY = 0.6


def is_memory_url(db_url: str) -> bool:
    """An in-memory SQLite database (`sqlite://`, `sqlite:///:memory:`...)."""
    if not db_url.startswith("sqlite"):
        return False
    return not make_url(db_url).database or ":memory:" in db_url


class AtlasStore:
    def __init__(self, db_url: str) -> None:
        self.db_url = db_url
        kwargs: dict[str, Any] = {}
        if db_url.startswith("sqlite"):
            if is_memory_url(db_url):
                kwargs = {
                    "poolclass": StaticPool,
                    "connect_args": {"check_same_thread": False},
                }
        else:
            kwargs = {"pool_pre_ping": True}
        self.engine: Engine = create_engine(db_url, **kwargs)
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.is_postgres = self.engine.dialect.name == "postgresql"

    # ---- infra -----------------------------------------------------------------------

    def create_all(self) -> None:
        Base.metadata.create_all(self.engine)

    def _insert(self, model: type[Base]):
        return (postgresql.insert if self.is_postgres else sqlite.insert)(model)

    def _notify(self, session: Session, event: str, payload: dict[str, Any]) -> None:
        if not self.is_postgres:
            return
        body = json.dumps({"type": event, **payload}, default=str)
        session.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": CHANNEL, "payload": body},
        )

    def notify(self, event: str, payload: dict[str, Any]) -> None:
        with self._sessions.begin() as session:
            self._notify(session, event, payload)

    # ---- screens ---------------------------------------------------------------------

    def _ensure_app(
        self, session: Session, package: str, app_version: str | None
    ) -> None:
        now = utcnow()
        session.execute(
            self._insert(App)
            .values(package=package, app_versions=[], first_seen=now, last_seen=now)
            .on_conflict_do_nothing(index_elements=["package"])
        )
        app = session.get(App, package)
        assert app is not None
        app.last_seen = now
        app.app_versions = _merge(app.app_versions, app_version)

    def _add_variant(self, session: Session, screen_id: int, fp: Fingerprint) -> bool:
        result = session.execute(
            self._insert(ScreenFingerprint)
            .values(
                key=fp.key,
                screen_id=screen_id,
                paths=sorted(fp.paths),
                sparse=fp.sparse,
            )
            .on_conflict_do_nothing(index_elements=["key"])
            .returning(ScreenFingerprint.key)
        )
        return result.first() is not None  # no row back = key already taken

    def _screen_by_key(self, session: Session, key: str) -> Screen | None:
        return session.scalar(
            select(Screen)
            .join(ScreenFingerprint, ScreenFingerprint.screen_id == Screen.id)
            .where(ScreenFingerprint.key == key)
        )

    def match_screen(
        self, fp: Fingerprint, package: str, activity: str | None, threshold: float
    ) -> ScreenRecord | None:
        with self._sessions.begin() as session:
            exact = self._screen_by_key(session, fp.key)
            if exact is not None:
                return _screen_record(exact)
            same_activity = (
                Screen.activity.is_(None)
                if activity is None
                else Screen.activity == activity
            )
            rows = session.execute(
                select(
                    ScreenFingerprint.screen_id,
                    ScreenFingerprint.paths,
                    ScreenFingerprint.sparse,
                )
                .join(Screen, Screen.id == ScreenFingerprint.screen_id)
                .where(
                    and_(
                        Screen.package == package,
                        same_activity,
                        ScreenFingerprint.sparse == fp.sparse,
                    )
                )
            ).all()
            best_id: int | None = None
            best_score = -1.0
            if fp.sparse:
                mine = _phash_digest(fp)
                if mine is not None:
                    ref = imagehash.hex_to_hash(mine)
                    for screen_id, paths, _ in rows:
                        digest = next(
                            (p[6:] for p in paths if p.startswith("phash:")), None
                        )
                        if digest is None:
                            continue
                        try:
                            distance = ref - imagehash.hex_to_hash(digest)
                        except ValueError:  # different hash sizes
                            continue
                        score = 1.0 - distance / 64.0
                        if distance <= PHASH_MAX_DISTANCE and score > best_score:
                            best_id, best_score = screen_id, score
            else:
                # near matches are kept as references: unless a screen looks like
                # all of them, small successive changes would match anything
                floor = min(MIN_VARIANT_SIMILARITY, threshold)
                best: dict[int, float] = {}
                drifted: set[int] = set()
                for screen_id, stored, _ in rows:
                    paths = frozenset(stored)
                    score = similarity(fp.paths, paths)
                    if score < floor:
                        drifted.add(screen_id)
                    # `covering`: something new lies over the screen
                    if score >= threshold and not fp.covering - paths:
                        best[screen_id] = max(score, best.get(screen_id, 0.0))
                for screen_id, score in best.items():
                    if screen_id not in drifted and score > best_score:
                        best_id, best_score = screen_id, score
            if best_id is None:
                return None
            if self._add_variant(session, best_id, fp):
                self._notify(session, "screen", {"id": best_id})
            screen = session.get(Screen, best_id)
            assert screen is not None
            return _screen_record(screen)

    def get_screen(self, screen_id: int) -> ScreenRecord | None:
        with self._sessions() as session:
            row = session.get(Screen, screen_id)
            return _screen_record(row) if row is not None else None

    def upsert_screen(
        self,
        fp: Fingerprint,
        package: str,
        activity: str | None,
        *,
        name: str,
        description: str,
        is_obstacle: bool,
        thumbnail: bytes | None,
        elements: list[str],
        locale: str | None,
        app_version: str | None,
    ) -> ScreenRecord:
        with self._sessions.begin() as session:
            existing = self._screen_by_key(session, fp.key)
            if existing is not None:
                existing.locales = _merge(existing.locales, locale)
                existing.app_versions = _merge(existing.app_versions, app_version)
                self._notify(session, "screen", {"id": existing.id})
                return _screen_record(existing)
            self._ensure_app(session, package, app_version)
            now = utcnow()
            screen = Screen(
                package=package,
                activity=activity,
                name=name,
                description=description,
                is_obstacle=is_obstacle,
                thumbnail=thumbnail,
                elements=list(elements),
                locales=[locale] if locale else [],
                app_versions=[app_version] if app_version else [],
                first_seen=now,
                last_seen=now,
                hits=0,
            )
            session.add(screen)
            session.flush()
            if not self._add_variant(session, screen.id, fp):
                # lost the race: another transaction owns this fingerprint, drop our orphan
                session.execute(delete(Screen).where(Screen.id == screen.id))
                session.expunge(screen)
                winner = self._screen_by_key(session, fp.key)
                assert winner is not None
                return _screen_record(winner)
            self._notify(session, "screen", {"id": screen.id})
            return _screen_record(screen)

    def touch_screen(
        self, screen_id: int, locale: str | None, app_version: str | None
    ) -> None:
        with self._sessions.begin() as session:
            screen = session.get(Screen, screen_id)
            if screen is None:
                return
            screen.hits = Screen.hits + 1  # type: ignore[assignment]
            screen.last_seen = utcnow()
            screen.locales = _merge(screen.locales, locale)
            screen.app_versions = _merge(screen.app_versions, app_version)
            self._notify(session, "screen", {"id": screen_id})

    def set_screen_home(self, screen_id: int, is_home: bool) -> None:
        """Flag (or clear) the app's home screen. Atlas sets it from AI answers and
        never clears it; call with False to fix a wrong flag. Unknown id: no-op."""
        with self._sessions.begin() as session:
            screen = session.get(Screen, screen_id)
            if screen is None or screen.is_home == is_home:
                return
            screen.is_home = is_home
            self._notify(session, "screen", {"id": screen_id})

    # ---- policies --------------------------------------------------------------------

    def get_policy(
        self, goal: str, screen_id: int, *, scope: str | None = None
    ) -> PolicyRecord | None:
        """Active goal policy of the screen, else its global one (`scope` restricts)."""
        with self._sessions() as session:
            base = select(Policy).where(
                Policy.screen_id == screen_id, Policy.active.is_(True)
            )
            order = Policy.id.desc()
            row = None
            if scope in (None, "goal"):
                row = session.scalar(
                    base.where(Policy.scope == "goal", Policy.goal == goal).order_by(
                        order
                    )
                )
            if row is None and scope in (None, "global"):
                row = session.scalar(
                    base.where(Policy.scope == "global").order_by(order)
                )
            return _policy_record(row) if row is not None else None

    def save_policy(
        self,
        *,
        goal: str | None,
        screen_id: int,
        recipe: list[RecipeStep],
        scope: Literal["goal", "global"],
        completes_goal: bool = False,
        source: str = "ai",
        instance_templates: Iterable[str] = (),
        instance_nodes: Iterable[NodeLike] = (),
    ) -> PolicyRecord:
        """New active policy (replaces the same key). Instance templates/nodes are
        merged (the union); a global obstacle never has any (ignored)."""
        if scope == "goal":
            if not goal:
                raise ValueError("scope='goal' requires a non-empty goal")
        elif scope == "global":
            if goal is not None:
                raise ValueError("scope='global' requires goal=None")
        else:
            raise ValueError(f"unknown scope {scope!r}")
        with self._sessions.begin() as session:
            # serialise writers per screen (no-op on SQLite)
            session.execute(
                select(Screen.id).where(Screen.id == screen_id).with_for_update()
            )
            same_key = and_(
                Policy.scope == scope,
                Policy.screen_id == screen_id,
                Policy.active.is_(True),
                Policy.goal.is_(None) if goal is None else Policy.goal == goal,
            )
            session.execute(
                update(Policy).where(same_key).values(active=False, updated_at=utcnow())
            )
            row = Policy(
                scope=scope,
                goal=goal,
                screen_id=screen_id,
                recipe=[step.model_dump(mode="json") for step in recipe],
                completes_goal=completes_goal,
                source=source,
                **_instance_columns(
                    [*instance_templates, *instance_nodes] if scope == "goal" else []
                ),
            )
            session.add(row)
            session.flush()
            self._notify(session, "policy", {"id": row.id})
            return _policy_record(row)

    def _policy(self, session: Session, policy_id: int) -> Policy:
        row = session.get(Policy, policy_id)
        if row is None:
            raise KeyError(f"policy {policy_id} not found")
        return row

    def record_policy_failure(
        self, policy_id: int, max_consecutive: int
    ) -> PolicyRecord:
        with self._sessions.begin() as session:
            session.execute(
                update(Policy)
                .where(Policy.id == policy_id)
                .values(
                    failure=Policy.failure + 1,
                    consecutive_failures=Policy.consecutive_failures + 1,
                    updated_at=utcnow(),
                )
            )
            session.execute(
                update(Policy)
                .where(
                    Policy.id == policy_id,
                    Policy.consecutive_failures >= max_consecutive,
                )
                .values(active=False)
            )
            session.expire_all()
            row = self._policy(session, policy_id)
            self._notify(session, "policy", {"id": policy_id})
            return _policy_record(row)

    def confirm_policies(self, policy_ids: Iterable[int]) -> None:
        ids = list(policy_ids)
        if not ids:
            return
        with self._sessions.begin() as session:
            session.execute(
                update(Policy)
                .where(Policy.id.in_(ids))
                .values(
                    success=Policy.success + 1,
                    consecutive_failures=0,
                    updated_at=utcnow(),
                )
            )
            for policy_id in ids:
                self._notify(session, "policy", {"id": policy_id})

    def mark_completes_goal(self, policy_id: int) -> None:
        with self._sessions.begin() as session:
            session.execute(
                update(Policy)
                .where(Policy.id == policy_id)
                .values(completes_goal=True, updated_at=utcnow())
            )
            self._notify(session, "policy", {"id": policy_id})

    def set_terminal_screen(self, policy_id: int, screen_id: int) -> None:
        """Remember the screen that shows this policy's goal reached.

        One terminal per policy (the last one seen wins), matched by screen id
        only: the local state of that screen is ignored (known limitation).
        """
        with self._sessions.begin() as session:
            session.execute(
                update(Policy)
                .where(Policy.id == policy_id)
                .values(terminal_screen_id=screen_id, updated_at=utcnow())
            )
            self._notify(session, "policy", {"id": policy_id})

    def unmark_completes_goal(self, policy_id: int) -> None:
        """The goal turned out not reached after this policy: forget it completes."""
        with self._sessions.begin() as session:
            session.execute(
                update(Policy)
                .where(Policy.id == policy_id)
                .values(
                    completes_goal=False, terminal_screen_id=None, updated_at=utcnow()
                )
            )
            self._notify(session, "policy", {"id": policy_id})

    def update_policy_recipe(
        self,
        policy_id: int,
        recipe: list[RecipeStep],
        *,
        instance_templates: Iterable[str] | None = None,
        instance_nodes: Iterable[NodeLike] | None = None,
    ) -> None:
        """New recipe; `instance_nodes` (or bare `instance_templates`) replace the
        instance when given (goal policies only: a global obstacle keeps [])."""
        values: dict[str, Any] = {
            "recipe": [s.model_dump(mode="json") for s in recipe],
            "updated_at": utcnow(),
        }
        with self._sessions.begin() as session:
            if instance_templates is not None or instance_nodes is not None:
                scope = self._policy(session, policy_id).scope
                if scope == "goal":
                    values.update(
                        _instance_columns(
                            [*(instance_templates or ()), *(instance_nodes or ())]
                        )
                    )
            session.execute(
                update(Policy).where(Policy.id == policy_id).values(**values)
            )
            self._notify(session, "policy", {"id": policy_id})

    def mark_strict(self, policy_id: int, step: RecipeStep) -> None:
        """Store that a step's selectors need their exact label (see Selector.strict)."""

        def key(sel: Selector) -> tuple[str | None, ...]:
            return (
                sel.resource_id,
                sel.structural_path,
                sel.locale,
                sel.text,
                sel.content_desc,
                sel.row_text,
                sel.within,
                sel.question,
                sel.checked,
            )

        keys = [key(s) for s in step.selectors]
        with self._sessions.begin() as session:
            policy = session.get(Policy, policy_id)
            if policy is None:
                return
            recipe = [RecipeStep.model_validate(s) for s in policy.recipe]
            for stored in recipe:
                if stored.type == step.type and keys == [
                    key(s) for s in stored.selectors
                ]:
                    stored.selectors = [s.model_copy() for s in step.selectors]
            policy.recipe = [s.model_dump(mode="json") for s in recipe]
            policy.updated_at = utcnow()
            self._notify(session, "policy", {"id": policy_id})

    # ---- transitions -----------------------------------------------------------------

    def record_transition(
        self, from_screen: int, to_screen: int, goal: str, action: RecipeStep
    ) -> None:
        with self._sessions.begin() as session:
            stmt = self._insert(Transition).values(
                from_screen=from_screen,
                to_screen=to_screen,
                goal=goal,
                action=action.model_dump(mode="json"),
                action_hash=_action_hash(action),
                count=1,
                last_seen=utcnow(),
            )
            session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["from_screen", "to_screen", "goal", "action_hash"],
                    set_={"count": Transition.count + 1, "last_seen": utcnow()},
                )
            )
            self._notify(session, "screen", {"id": from_screen})

    # ---- runs ------------------------------------------------------------------------

    def create_run(
        self,
        device_id: str,
        goal: str,
        masked_variables: dict[str, Any],
        timeout_s: int | None = None,
    ) -> str:
        """`timeout_s`: this run's inactivity timeout (None: the config default)."""
        run_id = str(uuid.uuid4())
        with self._sessions.begin() as session:
            session.add(
                Run(
                    id=run_id,
                    device_id=device_id,
                    goal=goal,
                    variables=masked_variables,
                    timeout_s=timeout_s,
                )
            )
            self._notify(session, "run", {"id": run_id})
        return run_id

    def set_run_status(self, run_id: str, status: str) -> None:
        now = utcnow()
        with self._sessions.begin() as session:
            session.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(
                    status=status,
                    updated_at=now,
                    finished_at=None if status == "running" else now,
                )
            )
            self._notify(session, "run", {"id": run_id})

    def update_run_variables(
        self, run_id: str, masked_variables: dict[str, Any]
    ) -> None:
        """Replace a run's stored variables (already masked by the caller)."""
        with self._sessions.begin() as session:
            session.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(variables=masked_variables, updated_at=utcnow())
            )
            self._notify(session, "run", {"id": run_id})

    def _touch_run(self, session: Session, run_id: str) -> None:
        session.execute(update(Run).where(Run.id == run_id).values(updated_at=utcnow()))

    def add_run_step(self, run_id: str, **fields: Any) -> int:
        with self._sessions.begin() as session:
            if "idx" not in fields:
                last = session.scalar(
                    select(func.max(RunStep.idx)).where(RunStep.run_id == run_id)
                )
                fields["idx"] = 0 if last is None else last + 1
            step = RunStep(run_id=run_id, **fields)
            session.add(step)
            session.flush()
            self._touch_run(session, run_id)
            self._notify(session, "step", {"id": step.id, "run_id": run_id})
            return step.id

    def update_run_step(self, step_id: int, **fields: Any) -> None:
        with self._sessions.begin() as session:
            step = session.get(RunStep, step_id)
            if step is None:
                raise KeyError(f"run step {step_id} not found")
            for name, value in fields.items():
                setattr(step, name, value)
            self._touch_run(session, step.run_id)
            self._notify(session, "step", {"id": step_id, "run_id": step.run_id})

    def expire_stale_runs(self, older_than: timedelta) -> int:
        """Expire running runs inactive for longer than their own timeout
        (`timeout_s`), else `older_than` (the config default)."""
        now = utcnow()
        with self._sessions.begin() as session:
            rows = session.execute(
                select(Run.id, Run.updated_at, Run.timeout_s).where(
                    Run.status == "running"
                )
            ).all()
            ids = []
            for run_id, updated_at, timeout_s in rows:
                if updated_at.tzinfo is None:  # SQLite returns naive UTC
                    updated_at = updated_at.replace(tzinfo=UTC)
                limit = older_than
                if timeout_s is not None:  # clamped: a bad row never blocks others
                    limit = timedelta(seconds=min(max(timeout_s, 1), _MAX_TIMEOUT_S))
                try:
                    stale = updated_at < now - limit
                except OverflowError:  # an absurd default: never expired
                    stale = False
                if stale:
                    ids.append(run_id)
            if not ids:
                return 0
            session.execute(
                update(Run)
                .where(Run.id.in_(ids), Run.status == "running")
                .values(status="expired", finished_at=utcnow())
            )
            for run_id in ids:
                self._notify(session, "run", {"id": run_id})
            return len(ids)

    def add_ai_call(self, run_id: str, **fields: Any) -> int:
        """Store one navigator call (fields already redacted by the caller)."""
        with self._sessions.begin() as session:
            row = AiCall(run_id=run_id, **fields)
            session.add(row)
            session.flush()
            self._touch_run(session, run_id)
            self._notify(session, "ai_call", {"id": row.id, "run_id": run_id})
            return row.id

    def ai_calls(self, run_id: str) -> list[dict[str, Any]]:
        with self._sessions() as session:
            return [
                {
                    "id": c.id,
                    "run_id": c.run_id,
                    "step_idx": c.step_idx,
                    "created_at": _iso(c.created_at),
                    "model": c.model,
                    "hint": c.hint,
                    "request": c.request,
                    "attempts": c.attempts,
                    "response": c.response,
                    "outcome": c.outcome,
                    "error": c.error,
                    "total_latency_ms": c.total_latency_ms,
                }
                for c in session.scalars(
                    select(AiCall).where(AiCall.run_id == run_id).order_by(AiCall.id)
                )
            ]

    # ---- devices ---------------------------------------------------------------------

    def upsert_device(self, device_id: str, info: DeviceInfo) -> None:
        """Create or merge a device profile: None fields keep the stored values; a
        new app list replaces the old one, keeping versions already known."""
        with self._sessions.begin() as session:
            session.execute(
                self._insert(Device)
                .values(device_id=device_id, updated_at=utcnow())
                .on_conflict_do_nothing(index_elements=["device_id"])
            )
            row = session.get(Device, device_id, with_for_update=self.is_postgres)
            assert row is not None
            for key, size in _DEVICE_STRINGS.items():
                value = getattr(info, key)
                if value is not None:  # oversized values are cut to the column
                    setattr(row, key, value[:size])
            if info.screen_size is not None:
                row.screen_w, row.screen_h = info.screen_size
            if info.apps is not None:
                row.apps = _merge_apps(row.apps or [], info)
            row.updated_at = utcnow()
            self._notify(session, "device", {"id": device_id})

    @staticmethod
    def _device_dict(row: Device) -> dict[str, Any]:
        size = (
            [row.screen_w, row.screen_h]
            if row.screen_w is not None and row.screen_h is not None
            else None
        )
        return {
            "device_id": row.device_id,
            "model": row.model,
            "manufacturer": row.manufacturer,
            "android_version": row.android_version,
            "locale": row.locale,
            "screen_size": size,
            "apps": row.apps,
            "app_count": None if row.apps is None else len(row.apps),
            "updated_at": _iso(row.updated_at),
        }

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            row = session.get(Device, device_id)
            return None if row is None else self._device_dict(row)

    def list_devices(self) -> list[dict[str, Any]]:
        with self._sessions() as session:
            return [
                self._device_dict(row)
                for row in session.scalars(select(Device).order_by(Device.device_id))
            ]

    # ---- web reads -------------------------------------------------------------------

    def list_apps(self) -> list[dict[str, Any]]:
        with self._sessions() as session:
            counts = dict(
                session.execute(
                    select(Screen.package, func.count()).group_by(Screen.package)
                ).all()
            )
            return [
                {
                    "package": app.package,
                    "label": app.label,
                    "screens": counts.get(app.package, 0),
                    "app_versions": app.app_versions,
                    "last_seen": _iso(app.last_seen),
                }
                for app in session.scalars(select(App).order_by(App.package))
            ]

    def app_graph(
        self, package: str
    ) -> tuple[list[ScreenRecord], list[dict[str, Any]]]:
        with self._sessions() as session:
            screens = list(
                session.scalars(
                    select(Screen).where(Screen.package == package).order_by(Screen.id)
                )
            )
            ids = [s.id for s in screens]
            transitions = (
                list(
                    session.scalars(
                        select(Transition)
                        .where(Transition.from_screen.in_(ids))
                        .order_by(Transition.id)
                    )
                )
                if ids
                else []
            )
            return (
                [_screen_record(s) for s in screens],
                [
                    {
                        "from_screen": t.from_screen,
                        "to_screen": t.to_screen,
                        "goal": t.goal,
                        "action": t.action,
                        "count": t.count,
                    }
                    for t in transitions
                ],
            )

    def goal_side_effect_steps(self, package: str) -> SideEffectSteps:
        """Read-only: steps of goal policies (active or not) on the app's screens
        that complete a goal or submit a form, every goal terminal screen, and the
        recipe screens of policies with instance templates (their terminal screens
        stay reachable: e.g. the app's home list after a send)."""
        final: set[tuple[int, str]] = set()
        submits: set[tuple[int, str]] = set()
        terminals: set[int] = set()
        instance: set[int] = set()
        with self._sessions() as session:
            rows = session.scalars(
                select(Policy)
                .join(Screen, Screen.id == Policy.screen_id)
                .where(Policy.scope == "goal", Screen.package == package)
            )
            for row in rows:
                if row.terminal_screen_id is not None:
                    terminals.add(row.terminal_screen_id)
                if row.instance_templates or row.instance_nodes:
                    instance.add(row.screen_id)
                try:
                    steps = [RecipeStep.model_validate(s) for s in row.recipe]
                except ValueError:
                    continue
                if not steps:
                    continue
                if row.completes_goal or row.terminal_screen_id is not None:
                    final.update(
                        (row.screen_id, sig) for sig in step_signatures(steps[-1])
                    )
                typed = False
                for step in steps:
                    if step.type == "type_text":
                        typed = True
                    elif typed and step.type in ("tap", "long_press"):
                        submits.update(
                            (row.screen_id, sig) for sig in step_signatures(step)
                        )
        return SideEffectSteps(
            frozenset(final),
            frozenset(submits),
            frozenset(terminals),
            frozenset(instance),
        )

    def screen_detail(self, screen_id: int) -> dict[str, Any]:
        with self._sessions() as session:
            screen = session.get(Screen, screen_id)
            if screen is None:
                raise KeyError(f"screen {screen_id} not found")
            variants = session.scalar(
                select(func.count())
                .select_from(ScreenFingerprint)
                .where(ScreenFingerprint.screen_id == screen_id)
            )
            policies = session.scalars(
                select(Policy).where(Policy.screen_id == screen_id).order_by(Policy.id)
            )
            return {
                "id": screen.id,
                "package": screen.package,
                "activity": screen.activity,
                "name": screen.name,
                "description": screen.description,
                "is_obstacle": screen.is_obstacle,
                "is_home": bool(screen.is_home),
                "has_thumbnail": screen.thumbnail is not None,
                "elements": screen.elements,
                "locales": screen.locales,
                "app_versions": screen.app_versions,
                "first_seen": _iso(screen.first_seen),
                "last_seen": _iso(screen.last_seen),
                "hits": screen.hits,
                "variants": variants,
                "policies": [
                    {
                        "id": p.id,
                        "scope": p.scope,
                        "goal": p.goal,
                        "recipe": p.recipe,
                        "completes_goal": p.completes_goal,
                        "terminal_screen_id": p.terminal_screen_id,
                        "instance_templates": templates_of(_instance_nodes(p)),
                        "instance_nodes": [
                            n.model_dump(mode="json") for n in _instance_nodes(p)
                        ],
                        "source": p.source,
                        "success": p.success,
                        "failure": p.failure,
                        "consecutive_failures": p.consecutive_failures,
                        "active": p.active,
                    }
                    for p in policies
                ],
            }

    def thumbnail(self, screen_id: int) -> bytes | None:
        with self._sessions() as session:
            return session.scalar(
                select(Screen.thumbnail).where(Screen.id == screen_id)
            )

    def recent_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._runs(select(Run).order_by(Run.started_at.desc()).limit(limit))

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """One run, as in `recent_runs`. None if unknown."""
        return next(iter(self._runs(select(Run).where(Run.id == run_id))), None)

    def _runs(self, query: Select[tuple[Run]]) -> list[dict[str, Any]]:
        calls = (
            select(func.count())
            .where(AiCall.run_id == Run.id)
            .correlate(Run)
            .scalar_subquery()
        )
        with self._sessions() as session:
            return [
                {
                    "id": r.id,
                    "device_id": r.device_id,
                    "goal": r.goal,
                    "variables": r.variables,
                    "status": r.status,
                    "started_at": _iso(r.started_at),
                    "updated_at": _iso(r.updated_at),
                    "finished_at": _iso(r.finished_at),
                    "ai_calls": n,
                }
                for r, n in session.execute(query.add_columns(calls))
            ]

    def run_steps(self, run_id: str) -> list[dict[str, Any]]:
        with self._sessions() as session:
            return [
                {
                    "id": s.id,
                    "idx": s.idx,
                    "screen_id": s.screen_id,
                    "policy_id": s.policy_id,
                    "recipe_pos": s.recipe_pos,
                    "action": s.action,
                    "source": s.source,
                    "executed": s.executed,
                    "outcome_error": s.outcome_error,
                    "created_at": _iso(s.created_at),
                }
                for s in session.scalars(
                    select(RunStep)
                    .where(RunStep.run_id == run_id)
                    .order_by(RunStep.idx, RunStep.id)
                )
            ]

    def last_change_marker(self) -> str:
        with self._sessions() as session:
            stamps = [
                session.scalar(select(func.max(Screen.last_seen))),
                session.scalar(select(func.max(Policy.updated_at))),
                session.scalar(select(func.max(Transition.last_seen))),
                session.scalar(select(func.max(Run.updated_at))),
                session.scalar(select(func.max(RunStep.created_at))),
                session.scalar(select(func.max(Device.updated_at))),
                session.scalar(select(func.max(AiCall.created_at))),
            ]
            counts = [
                session.scalar(select(func.count()).select_from(model))
                for model in (Screen, Policy, Transition, RunStep, Device, AiCall)
            ]
            parts = [_iso(s) or "" for s in stamps] + [str(c) for c in counts]
            return "|".join(parts)
