"""Reach a known screen by following the atlas's recorded transitions, without AI;
or go to an app's home by a cold start (task 19).

Read-only on the atlas: only the `runs` / `run_steps` rows of the navigation are
written (plus the screen hits every observation records).
"""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError

from adb_atlas.contract import (
    Action,
    Observation,
    Outcome,
    RunStatus,
    Target,
    VariableValue,
)
from adb_atlas.engine import serve
from adb_atlas.engine.observe import UNREADABLE, Patience
from adb_atlas.engine.run import RunFinishedError
from adb_atlas.engine.state import ObsContext
from adb_atlas.knowledge.store import AtlasStore, ScreenRecord, SideEffectSteps
from adb_atlas.recipe import RecipeStep, step_signatures

if TYPE_CHECKING:
    from adb_atlas.atlas import AtlasConfig

# edge actions navigation may replay: no typing, no file, no variable request
USABLE_TYPES = frozenset({"tap", "long_press", "back", "swipe", "home", "launch_app"})
NEEDS_TARGET = frozenset({"tap", "long_press"})
# the only actions allowed into a goal terminal screen (they never trigger a goal)
SAFE_INTO_TERMINAL = frozenset({"back", "home", "launch_app"})
_PLACEHOLDER = re.compile(r"\{(\w+)\}")

EdgeKey = tuple[int, int, str]


def navigation_goal(target_screen_id: int) -> str:
    return f"navigate:{target_screen_id}"


def home_goal(package: str) -> str:
    return f"navigate:home:{package}"


@dataclass(frozen=True)
class Edge:
    from_screen: int
    to_screen: int
    step: RecipeStep
    count: int
    key: EdgeKey


def _placeholders(step: RecipeStep) -> set[str]:
    names: set[str] = set()
    for sel in step.selectors:
        for value in (
            sel.text,
            sel.content_desc,
            sel.inner_text,
            sel.row_text,
            sel.within,
        ):
            if value:
                names.update(_PLACEHOLDER.findall(value))
    return names


def usable(step: RecipeStep, variables: Mapping[str, VariableValue]) -> bool:
    """A replayable edge: allowed type, every templated variable provided."""
    return step.type in USABLE_TYPES and _placeholders(step) <= variables.keys()


def edges_from(
    transitions: Iterable[dict[str, Any]], variables: Mapping[str, VariableValue]
) -> list[Edge]:
    """Usable edges of recorded transitions (unparseable actions are skipped)."""
    out: list[Edge] = []
    for t in transitions:
        a, b = t["from_screen"], t["to_screen"]
        if a == b:
            continue
        try:
            step = RecipeStep.model_validate(t["action"])
        except ValidationError:
            continue
        if not usable(step, variables):
            continue
        key = (a, b, json.dumps(t["action"], sort_keys=True))
        out.append(Edge(a, b, step, int(t.get("count") or 1), key))
    return out


def side_effect(edge: Edge, fx: SideEffectSteps) -> bool:
    """An edge that may redo a goal's effect (post, send, delete): never followed.

    (1) the last step of a goal policy on that screen that completes the goal or
    has a terminal screen; (2) any non back/home/launch_app edge into a goal
    terminal screen; (3) a tap/long_press after a type_text in a goal recipe there
    (a form submit); (4) any edge into a screen specific to a variable instance
    (recipe or terminal screen of a goal policy with instance templates, e.g. a
    conversation): graph navigation has no variables, so it could not tell which
    instance it lands on. Policies count active or not.
    """
    if edge.to_screen in fx.instance_screens:
        return True
    sigs = step_signatures(edge.step)
    if any((edge.from_screen, sig) in fx.final for sig in sigs):
        return True
    if edge.to_screen in fx.terminals and edge.step.type not in SAFE_INTO_TERMINAL:
        return True
    return edge.step.type in NEEDS_TARGET and any(
        (edge.from_screen, sig) in fx.submits for sig in sigs
    )


def shortest_path(edges: list[Edge], start: int, goal: int) -> list[Edge] | None:
    """BFS (edge cost 1). Parallel edges: the most frequent one; ties: first seen."""
    best: dict[tuple[int, int], Edge] = {}
    for e in sorted(edges, key=lambda e: -e.count):  # stable: first seen wins ties
        best.setdefault((e.from_screen, e.to_screen), e)
    out: dict[int, list[Edge]] = {}
    for e in best.values():
        out.setdefault(e.from_screen, []).append(e)
    for targets in out.values():
        targets.sort(key=lambda e: (-e.count, e.to_screen))
    prev: dict[int, Edge] = {}
    seen = {start}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        if node == goal:
            break
        for e in out.get(node, []):
            if e.to_screen not in seen:
                seen.add(e.to_screen)
                prev[e.to_screen] = e
                queue.append(e.to_screen)
    if goal not in seen:
        return None
    path: list[Edge] = []
    node = goal
    while node != start:
        e = prev[node]
        path.append(e)
        node = e.from_screen
    return path[::-1]


class NavigationRun:
    """Same contract as `Run` (next_step / report / finish), never asks the AI.

    Give `target` (a known screen, reached along recorded transitions) or
    `home_package` (the app's home: one cold start, then known startup popups
    dismissed; see `_home_step`)."""

    def __init__(
        self,
        *,
        run_id: str,
        device_id: str,
        target: ScreenRecord | None,
        variables: Mapping[str, VariableValue],
        config: AtlasConfig,
        store: AtlasStore,
        home_package: str | None = None,
    ) -> None:
        if (target is None) == (home_package is None):
            raise ValueError("give exactly one of target or home_package")
        self.id = run_id
        self.device_id = device_id
        self.target_screen_id = target.id if target is not None else None
        self.goal = (
            navigation_goal(target.id)
            if target is not None
            else home_goal(home_package or "")
        )
        self.status: RunStatus = "running"
        self._target = target
        self._variables: dict[str, VariableValue] = dict(variables)
        self._config = config
        self._store = store
        self._patience = Patience()
        self._steps = 0
        self._last_row: int | None = None
        self._last_edge: Edge | None = None  # for report(); reset there
        # last served edge and the screen identity/state it was served on
        self._served: tuple[Edge, str, str] | None = None
        self._dropped: set[EdgeKey] = set()  # unresolvable/failed in this navigation
        self._ident: str | None = None
        self._state: str | None = None
        self._streak = 0
        self._obstacle: tuple[int, int, int] | None = None  # (policy, screen, pos)
        # home navigation (task 19): exactly one cold launch_app, first
        self._home_package = home_package
        self._cold_launched = False
        self._unknown_waited = False  # one wait on an unknown screen (splash)

    # ---- public API ------------------------------------------------------------------

    def next_step(self, obs: Observation) -> Action:
        self._check_open()
        if obs.device_info is not None:
            self._store.upsert_device(self.device_id, obs.device_info)
        ctx = self._patience.observe(obs, self._store, self._config)
        if self._home_package is not None:
            return self._home_step(ctx, self._home_package)
        assert self._target is not None
        if (
            isinstance(ctx, ObsContext)
            and ctx.screen is not None
            and ctx.screen.id == self._target.id
        ):  # even on the last allowed step
            return self._terminal("done", f"reached {ctx.screen.name}", ctx)
        if self._steps >= self._config.max_steps:
            current = ctx if isinstance(ctx, ObsContext) else None
            return self._terminal("failed", "max_steps", current)
        if self._patience.exhausted:
            return self._terminal("failed", UNREADABLE)
        if isinstance(ctx, str):  # invalid dump or loading
            return self._emit(Action(type="wait", source="atlas", reason=ctx))
        self._drop_ineffective(ctx)
        self._track(ctx)
        screen = ctx.screen
        if screen is None:
            return self._terminal("failed", "unknown screen: no AI in navigation", ctx)
        if self._streak >= self._config.loop_threshold:
            return self._terminal("failed", "navigation stuck", ctx)
        action = self._obstacle_step(ctx, screen)
        if action is not None:
            return action
        return self._plan_step(ctx, screen)

    def report(self, outcome: Outcome) -> None:
        self._check_open()
        if self._last_row is None:
            return
        if outcome.ok:
            self._store.update_run_step(self._last_row, executed=True)
            return
        self._store.update_run_step(
            self._last_row, executed=False, outcome_error=outcome.error
        )
        if self._last_edge is not None:  # not executable here: try another way
            self._dropped.add(self._last_edge.key)
            self._last_edge = None

    def finish(
        self, status: Literal["done", "aborted", "failed"], *, learn: bool = True
    ) -> None:
        """End the navigation. Repeating the final status is a no-op; another raises.
        `learn` as in `Run.finish`: a navigation never teaches anything."""
        if self.status != "running":
            if status == self.status:
                return
            raise RunFinishedError(f"run {self.id} is already {self.status}")
        self._close(status)

    # ---- planning --------------------------------------------------------------------

    def _drop_ineffective(self, ctx: ObsContext) -> None:
        """An edge that left the same screen identity and state did nothing here."""
        served, self._served = self._served, None
        if served is not None and (ctx.ident, ctx.state) == served[1:]:
            self._dropped.add(served[0].key)

    def _track(self, ctx: ObsContext) -> None:
        """Loop streak (same screen and local state) and obstacle recipe cursor."""
        if ctx.ident == self._ident and ctx.state == self._state:
            self._streak += 1
        else:
            self._streak = 1
        if ctx.ident != self._ident:
            self._obstacle = None
        self._ident, self._state = ctx.ident, ctx.state

    def _graph(self, screen: ScreenRecord) -> tuple[dict[int, str], list[Edge]]:
        """Screen names and usable, not dropped edges of the target's app (and of the
        current screen's app when it differs)."""
        names: dict[int, str] = {}
        transitions: list[dict[str, Any]] = []
        final: set[tuple[int, str]] = set()
        submits: set[tuple[int, str]] = set()
        terminals: set[int] = set()
        instance: set[int] = set()
        for package in dict.fromkeys((self._target.package, screen.package)):
            screens, trans = self._store.app_graph(package)
            names.update((s.id, s.name) for s in screens)
            transitions.extend(trans)
            fx = self._store.goal_side_effect_steps(package)
            final |= fx.final
            submits |= fx.submits
            terminals |= fx.terminals
            instance |= fx.instance_screens
        effects = SideEffectSteps(
            frozenset(final),
            frozenset(submits),
            frozenset(terminals),
            frozenset(instance),
        )
        edges = [
            e
            for e in edges_from(transitions, self._variables)
            if e.key not in self._dropped and not side_effect(e, effects)
        ]
        return names, edges

    def _home_step(self, ctx: ObsContext | str, package: str) -> Action:
        """Home = cold start (task 19): the first action force-stops and restarts
        the app, which then opens on its main screen. Known global obstacles
        (startup popups, permission dialogs of any package) are then dismissed
        by their recipes; any other screen of the app, known or not, is home. An
        unknown one gets ONE wait first (a splash, a delayed popup), then is home.
        Still another app, or an obstacle with nothing to serve, for
        `loop_threshold` observations: failed "home not reached"."""
        current = ctx if isinstance(ctx, ObsContext) else None
        if not self._cold_launched:
            return self._cold_launch(current, package)
        if self._steps >= self._config.max_steps:
            return self._terminal("failed", "max_steps", current)
        if self._patience.exhausted:
            return self._terminal("failed", UNREADABLE)
        if isinstance(ctx, str):  # invalid dump or loading
            return self._emit(Action(type="wait", source="atlas", reason=ctx))
        self._track(ctx)
        screen = ctx.screen
        obstacle = screen is not None and screen.is_obstacle
        if not obstacle and ctx.obs.package == package:
            if screen is None and not self._unknown_waited:
                self._unknown_waited = True
                wait = Action(type="wait", source="atlas", reason="unknown screen")
                return self._emit(wait, ctx)
            name = screen.name if screen is not None else package
            return self._terminal("done", f"home: {name}", ctx)
        if self._streak >= self._config.loop_threshold:
            return self._terminal("failed", "home not reached", ctx)
        if screen is not None and obstacle:
            action = self._obstacle_step(ctx, screen)
            if action is not None:
                return action
        reason = f"waiting for {package}" if not obstacle else "obstacle"
        return self._emit(Action(type="wait", source="atlas", reason=reason), ctx)

    def _plan_step(self, ctx: ObsContext, screen: ScreenRecord) -> Action:
        assert self._target is not None
        names, edges = self._graph(screen)
        while True:  # each pass drops one edge: bounded by the edge count
            path = shortest_path(edges, screen.id, self._target.id)
            if not path:
                return self._terminal(
                    "failed",
                    f"no known path from {screen.name} to {self._target.name}",
                    ctx,
                )
            edge = path[0]
            ok, target = self._resolve(edge.step, ctx)
            if ok:
                to_name = names.get(edge.to_screen, f"screen {edge.to_screen}")
                reason = f"navigate: {screen.name} → {to_name} ({len(path)} left)"
                action = self._serve(ctx, edge.step, target, reason)
                if action is not None:
                    self._last_edge = edge
                    self._served = (edge, ctx.ident, ctx.state)
                    return action
            self._dropped.add(edge.key)
            edges = [e for e in edges if e.key != edge.key]

    def _cold_launch(self, ctx: ObsContext | None, package: str) -> Action:
        """Force-stop and restart the app (home navigation only, once per
        navigation): it then opens on its main screen. Resets the app's state."""
        self._cold_launched = True
        action = Action(
            type="launch_app",
            package=package,
            cold=True,
            source="atlas",
            screen_id=ctx.screen_id if ctx else None,
            reason=f"navigate home: cold start of {package}",
        )
        return self._emit(action, ctx)

    def _obstacle_step(self, ctx: ObsContext, screen: ScreenRecord) -> Action | None:
        """Next step of the screen's global obstacle policy, if any is servable:
        proven, and only dismissing (task 19)."""
        if not screen.is_obstacle:
            return None
        policy = self._store.get_policy(self.goal, screen.id, scope="global")
        if policy is None or not serve.dismissal_only(policy.recipe):
            return None
        if not serve.proven(policy):
            return None  # unproven (spec §5.4): the graph only
        pos = 0
        if self._obstacle is not None and self._obstacle[:2] == (policy.id, screen.id):
            pos = self._obstacle[2]
        if pos >= len(policy.recipe):  # recipe done, still here: use the graph
            return None
        step = policy.recipe[pos]
        ok, target = self._resolve(step, ctx)
        if not ok:
            return None
        reason = f"{screen.name} — obstacle step {pos + 1}/{len(policy.recipe)}"
        action = self._serve(ctx, step, target, reason, policy_id=policy.id, pos=pos)
        if action is not None:
            self._obstacle = (policy.id, screen.id, pos + 1)
        return action

    def _resolve(self, step: RecipeStep, ctx: ObsContext) -> tuple[bool, Target | None]:
        """(servable, target): first resolving selector, else the step's rel_point;
        back/home/launch_app/swipe need none."""
        if step.selectors:
            found = serve.resolve_first(step.selectors, ctx, self._variables)
            if found is not None:
                sel, node = found
                return True, serve.node_target(node, sel, ctx.obs.screen_size)
        if step.rel_point is not None:
            return True, Target(rel_point=step.rel_point)
        return step.type not in NEEDS_TARGET, None

    # ---- emitting --------------------------------------------------------------------

    def _serve(
        self,
        ctx: ObsContext,
        step: RecipeStep,
        target: Target | None,
        reason: str,
        *,
        policy_id: int | None = None,
        pos: int | None = None,
    ) -> Action | None:
        """The step's Action, recorded. None when it names an unknown variable."""
        try:
            action = serve.step_action(
                step, target, ctx, self._variables, "atlas", reason
            )
        except KeyError:
            return None
        return self._emit(action, ctx, step=step, policy_id=policy_id, pos=pos)

    def _emit(
        self,
        action: Action,
        ctx: ObsContext | None = None,
        *,
        step: RecipeStep | None = None,
        policy_id: int | None = None,
        pos: int | None = None,
    ) -> Action:
        """Record the action as a run step (masked) and count it."""
        self._last_row = self._store.add_run_step(
            self.id,
            screen_id=ctx.screen_id if ctx else None,
            policy_id=policy_id,
            recipe_pos=pos,
            action=serve.masked_action(action, step, self._variables),
            source="atlas",
        )
        self._last_edge = None
        self._steps += 1
        return action

    def _terminal(
        self,
        status: Literal["done", "failed"],
        reason: str,
        ctx: ObsContext | None = None,
    ) -> Action:
        action = Action(
            type=status,
            source="atlas",
            screen_id=ctx.screen_id if ctx else None,
            reason=reason,
        )
        self._emit(action, ctx)
        self._close(status)
        return action

    def _close(self, status: Literal["done", "aborted", "failed"]) -> None:
        self.status = status
        self._store.set_run_status(self.id, status)

    def _check_open(self) -> None:
        if self.status != "running":
            raise RunFinishedError(f"run {self.id} is {self.status}")
