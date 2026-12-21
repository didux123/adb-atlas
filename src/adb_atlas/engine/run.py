"""One execution of a goal on a device: observe → decide → learn, one action at a time."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal

from adb_atlas.ai.schema import (
    Navigator,
    NavigatorError,
    NavigatorRequest,
    NavigatorResponse,
)
from adb_atlas.contract import (
    Action,
    MissingVariable,
    Observation,
    Outcome,
    RunStatus,
    Target,
    VariableValue,
)
from adb_atlas.engine import serve
from adb_atlas.engine.state import ObsContext, Pending, Recipe, Source
from adb_atlas.knowledge.store import AtlasStore, ScreenRecord
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.parse import (
    InvalidDump,
    UiNode,
    compact_elements,
    is_loading,
    local_state,
    parse_dump,
)

if TYPE_CHECKING:
    from adb_atlas.atlas import AtlasConfig

# action types after which an unchanged screen is expected (not a failure)
NO_CHANGE_TYPES = frozenset({"wait", "push_file", "need_variable"})
HISTORY_SIZE = 10


class RunFinishedError(RuntimeError):
    """next_step/report called on a run that is no longer running."""


class Run:
    def __init__(
        self,
        *,
        run_id: str,
        device_id: str,
        goal: str,
        variables: Mapping[str, VariableValue],
        config: AtlasConfig,
        store: AtlasStore,
        navigator: Navigator,
    ) -> None:
        self.id = run_id
        self.device_id = device_id
        self.goal = goal
        self.status: RunStatus = "running"
        self._variables: dict[str, VariableValue] = dict(variables)
        self._config = config
        self._store = store
        self._nav = navigator
        self._steps = 0
        self._recipe: Recipe | None = None
        self._pending: Pending | None = None
        self._last_row: int | None = None
        # identity, local state and screen name of the previous observation
        self._ident: str | None = None
        self._state: str | None = None
        self._name: str | None = None
        self._previous_name: str | None = None
        self._streak = 0
        self._history: list[str] = []
        self._executed_policy_ids: list[int] = []
        self._last_executed_policy: int | None = None
        self._transition_from: tuple[int, RecipeStep] | None = None

    # ---- public API ------------------------------------------------------------------

    def next_step(self, obs: Observation) -> Action:
        self._check_open()
        if self._steps >= self._config.max_steps:
            return self._terminal("failed", "atlas", "max_steps")
        try:
            root = parse_dump(obs.ui_dump)
        except InvalidDump:
            return self._emit(
                Action(type="wait", source="atlas", reason="invalid dump")
            )
        if is_loading(root):
            return self._emit(Action(type="wait", source="atlas", reason="loading"))
        fp = serve.fingerprint(root, obs, self._config.sparse_min_interactive)
        screen = self._store.match_screen(
            fp, obs.package, obs.activity, self._config.similarity_threshold
        )
        if screen is not None:
            self._store.touch_screen(screen.id, obs.locale, obs.app_version)
        ctx = ObsContext(
            obs=obs, root=root, fp=fp, screen=screen, state=local_state(root)
        )
        hint = self._learn(ctx)
        action = self._decide(ctx, hint)
        self._ident, self._state, self._name = ctx.ident, ctx.state, ctx.name
        return action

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
        if self._pending is not None and self._pending.row_id == self._last_row:
            self._pending = None  # not executed: nothing to learn from it
            self._recipe = None

    def finish(self, status: Literal["done", "aborted", "failed"]) -> None:
        if self.status != "running":
            return
        self._close(status)

    def provide(self, variables: Mapping[str, VariableValue]) -> None:
        self._check_open()
        self._variables.update(variables)

    # ---- learning --------------------------------------------------------------------

    def _learn(self, ctx: ObsContext) -> str | None:
        """Learn from the pending action; update loop streak. Returns an AI hint."""
        pending, self._pending = self._pending, None
        self._transition_from = None
        exempt = pending is not None and pending.step.type in NO_CHANGE_TYPES
        if ctx.ident == self._ident and ctx.state == self._state and not exempt:
            self._streak += 1
        else:
            self._streak = 1
        if self._ident is not None and ctx.ident != self._ident:
            self._previous_name = self._name
        if pending is None:
            return None
        if ctx.ident != pending.ident or ctx.state != pending.state or exempt:
            if pending.policy_id not in self._executed_policy_ids:
                self._executed_policy_ids.append(pending.policy_id)
            self._last_executed_policy = pending.policy_id
            if ctx.screen is None:
                self._transition_from = (pending.screen_id, pending.step)
            elif ctx.screen.id != pending.screen_id:
                self._store.record_transition(
                    pending.screen_id, ctx.screen.id, self.goal, pending.step
                )
            return None
        self._store.record_policy_failure(
            pending.policy_id, self._config.max_consecutive_failures
        )
        self._recipe = None
        return "screen unchanged"

    def _known_screen(self, ctx: ObsContext, resp: NavigatorResponse) -> ScreenRecord:
        """Store the screen the AI just described, and the transition that led to it."""
        if ctx.screen is None:
            ctx.screen = self._store.upsert_screen(
                ctx.fp,
                ctx.obs.package,
                ctx.obs.activity,
                name=resp.screen_name,
                description=resp.screen_description,
                is_obstacle=resp.is_obstacle,
                thumbnail=serve.thumbnail(ctx.obs.screenshot),
                elements=compact_elements(ctx.root),
                locale=ctx.obs.locale,
                app_version=ctx.obs.app_version,
            )
        if self._transition_from is not None:
            from_id, step = self._transition_from
            self._transition_from = None
            if from_id != ctx.screen.id:
                self._store.record_transition(from_id, ctx.screen.id, self.goal, step)
        return ctx.screen

    # ---- decision --------------------------------------------------------------------

    def _decide(self, ctx: ObsContext, hint: str | None) -> Action:
        recipe = self._recipe
        if recipe is not None:
            if recipe.pos >= len(recipe.steps):
                self._recipe = None
                if recipe.completes_goal:  # still active ⇒ last step was executed
                    return self._terminal("done", "atlas", "goal completed", ctx)
            elif ctx.screen_id == recipe.screen_id:
                return self._serve(ctx)
            else:
                self._recipe = None  # popup or error screen: re-evaluate
        if self._streak >= self._config.loop_threshold:
            return self._ask(ctx, "loop")
        if ctx.screen is not None:
            policy = self._store.get_policy(self.goal, ctx.screen.id)
            if policy is not None and policy.recipe:
                self._recipe = Recipe(
                    policy.id,
                    ctx.screen.id,
                    policy.recipe,
                    policy.completes_goal,
                    "atlas",
                )
                return self._serve(ctx)
        return self._ask(ctx, hint)

    def _consult(
        self, ctx: ObsContext, hint: str | None
    ) -> Action | tuple[NavigatorResponse, list[RecipeStep], dict[int, UiNode]]:
        """Ask the AI; terminal answers come back as an Action, recipes as steps."""
        for _ in range(2):
            try:
                resp = self._nav.decide(self._request(ctx, hint))
            except NavigatorError as exc:
                return self._terminal("failed", "atlas", str(exc), ctx)
            if resp.is_loading:
                return self._emit(
                    Action(type="wait", source="ai", reason="loading"), ctx
                )
            if resp.impossible_reason:
                return self._terminal("failed", "ai", resp.impossible_reason, ctx)
            if resp.goal_reached and not resp.actions:
                if self._last_executed_policy is not None:
                    self._store.mark_completes_goal(self._last_executed_policy)
                return self._terminal("done", "ai", "goal reached", ctx)
            converted = serve.convert_response(resp, ctx, self._variables)
            if isinstance(converted, str):
                hint = converted
                continue
            return resp, *converted
        return self._terminal("failed", "atlas", f"invalid AI response: {hint}", ctx)

    def _ask(self, ctx: ObsContext, hint: str | None) -> Action:
        out = self._consult(ctx, hint)
        if isinstance(out, Action):
            return out
        resp, steps, nodes = out
        screen = self._known_screen(ctx, resp)
        self._start_ai_recipe(screen.id, resp, steps)
        return self._serve(ctx, nodes)

    def _start_ai_recipe(
        self, screen_id: int, resp: NavigatorResponse, steps: list[RecipeStep]
    ) -> None:
        policy = self._store.save_policy(
            goal=None if resp.is_obstacle else self.goal,
            screen_id=screen_id,
            recipe=steps,
            scope="global" if resp.is_obstacle else "goal",
            completes_goal=resp.goal_reached,
        )
        self._recipe = Recipe(policy.id, screen_id, steps, resp.goal_reached, "ai")

    def _repair(self, ctx: ObsContext) -> Action:
        """No selector of the current step resolves: re-identify with the AI."""
        recipe = self._recipe
        assert recipe is not None
        out = self._consult(ctx, "selector not found")
        if isinstance(out, Action):
            self._recipe = None
            return out
        resp, steps, nodes = out
        screen = self._known_screen(ctx, resp)
        rest = recipe.steps[recipe.pos :]
        if serve.same_shape(steps, recipe.steps):
            offset = 0
        elif serve.same_shape(steps, rest):
            offset = recipe.pos
        else:  # a different recipe replaces the stored one
            self._start_ai_recipe(screen.id, resp, steps)
            return self._serve(ctx, nodes)
        recipe.steps = serve.merge_selectors(recipe.steps, steps, offset)
        self._store.update_policy_recipe(recipe.policy_id, recipe.steps)
        return self._serve(ctx, {offset + i: n for i, n in nodes.items()})

    def _request(self, ctx: ObsContext, hint: str | None) -> NavigatorRequest:
        return NavigatorRequest(
            goal=self.goal,
            variables=serve.variable_infos(self._variables),
            elements=compact_elements(ctx.root),
            screenshot=ctx.obs.screenshot,
            history=self._history[-HISTORY_SIZE:],
            previous_screen=self._previous_name,
            hint=hint,
        )

    # ---- serving ---------------------------------------------------------------------

    def _serve(self, ctx: ObsContext, fresh: dict[int, UiNode] | None = None) -> Action:
        """Serve the current recipe step. `fresh`: nodes the AI just designated."""
        recipe = self._recipe
        assert recipe is not None and ctx.screen is not None
        pos = recipe.pos
        step = recipe.steps[pos]
        source: Source = "ai" if fresh is not None else recipe.source
        target: Target | None = None
        if fresh is not None and pos in fresh:
            target = serve.node_target(
                fresh[pos], step.selectors[-1], ctx.obs.screen_size
            )
        elif step.selectors:
            found = serve.resolve_first(step.selectors, ctx, self._variables)
            if found is None:
                if fresh is not None:  # AI node vanished: should not happen
                    self._recipe = None
                    return self._terminal("failed", "atlas", "selector not found", ctx)
                return self._repair(ctx)
            target = serve.node_target(found[1], found[0], ctx.obs.screen_size)
        elif step.rel_point is not None:
            target = Target(rel_point=step.rel_point)
        reason = f"{ctx.screen.name} — step {pos + 1}/{len(recipe.steps)}"
        try:
            action = serve.step_action(
                step, target, ctx, self._variables, source, reason
            )
        except KeyError as exc:  # template names a variable the caller did not give
            self._recipe = None
            name = exc.args[0]
            missing = MissingVariable(name=name, description="required by the recipe")
            return self._emit(
                Action(
                    type="need_variable",
                    missing=missing,
                    source=source,
                    screen_id=ctx.screen.id,
                    reason=f"unknown variable {name}",
                ),
                ctx,
            )
        self._emit(action, ctx, policy_id=recipe.policy_id, pos=pos, step=step)
        assert self._last_row is not None
        self._pending = Pending(
            step, recipe.policy_id, self._last_row, ctx.screen.id, ctx.ident, ctx.state
        )
        self._history.append(serve.history_line(ctx.screen.name, step))
        self._history = self._history[-HISTORY_SIZE:]
        recipe.pos += 1
        return action

    def _emit(
        self,
        action: Action,
        ctx: ObsContext | None = None,
        *,
        policy_id: int | None = None,
        pos: int | None = None,
        step: RecipeStep | None = None,
    ) -> Action:
        """Record the action as a run step (masked) and count it."""
        self._last_row = self._store.add_run_step(
            self.id,
            screen_id=ctx.screen_id if ctx else None,
            policy_id=policy_id,
            recipe_pos=pos,
            action=serve.masked_action(action, step, self._variables),
            source=action.source,
        )
        self._steps += 1
        return action

    def _terminal(
        self,
        status: Literal["done", "failed"],
        source: Source,
        reason: str,
        ctx: ObsContext | None = None,
    ) -> Action:
        action = Action(
            type=status,
            source=source,
            screen_id=ctx.screen_id if ctx else None,
            reason=reason,
        )
        self._emit(action, ctx)
        self._close(status)
        return action

    def _close(self, status: Literal["done", "aborted", "failed"]) -> None:
        """End the run. Policy confirmation per final status hooks in here."""
        self.status = status
        self._recipe = None
        self._store.set_run_status(self.id, status)

    # ---- misc ------------------------------------------------------------------------

    def _check_open(self) -> None:
        if self.status != "running":
            raise RunFinishedError(f"run {self.id} is {self.status}")
