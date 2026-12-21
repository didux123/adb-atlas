"""One execution of a goal on a device: observe → decide → learn, one action at a time."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

from adb_atlas.ai.schema import Navigator
from adb_atlas.contract import (
    Action,
    MissingVariable,
    Observation,
    Outcome,
    QueryKind,
    RunStatus,
    Target,
    VariableValue,
)
from adb_atlas.engine import serve
from adb_atlas.engine.discover import ALREADY_SERVED_HINT, HISTORY_SIZE, Discovery
from adb_atlas.engine.instance import mismatch_hint
from adb_atlas.engine.observe import observe
from adb_atlas.engine.query import Queries
from adb_atlas.engine.replay import Replays
from adb_atlas.engine.state import Ledger, ObsContext, Pending, Recipe, Resume, Source
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.recipe import RecipeStep

if TYPE_CHECKING:
    from adb_atlas.atlas import AtlasConfig

# action types after which an unchanged screen is expected (not a failure); a swipe
# may hit the end of a list; a query only asks the phone something
NO_CHANGE_TYPES = frozenset({"wait", "push_file", "need_variable", "swipe", "query"})
# the same action failing to execute this many times in a row ends the run
MAX_SAME_EXEC_FAILURES = 3
STUCK_PREFIX = "execution keeps failing: "


def action_key(action: Action) -> str:
    """Identity of an action for repeated-failure detection: type + selector + bounds."""
    target = action.target
    selector = target.selector if target is not None else None
    bounds = target.bounds if target is not None else None
    return json.dumps(
        [
            action.type,
            selector.model_dump_json() if selector is not None else None,
            list(bounds) if bounds is not None else None,
        ]
    )


class RunFinishedError(RuntimeError):
    """next_step/report called on a run that is no longer running."""


class Run(Discovery, Queries, Replays):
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
        self._failed_now: set[int] = set()  # policies failed in this next_step
        # (policy, screen) that failed in this run: never replayed there again
        self._failed_pairs: set[tuple[int, int]] = set()
        # (goal policy, screen) fully served in this run: never blindly re-served
        self._served_pairs: set[tuple[int, int]] = set()
        self._touched: set[int] = set()  # policies created/updated in this run
        self._fail_hint: str | None = None  # report(ok=False) error, for the AI
        self._history: list[str] = []
        self._ledger = Ledger()  # executed steps, confirmed when the run ends
        self._provided_on: str | None = None  # screen where provide() was called
        self._transition_from: tuple[int, RecipeStep] | None = None
        self._last_recipe: tuple[int | None, int] | None = None  # (policy, screen)
        # a goal-completing recipe ended: done once its terminal screen shows
        # (None: not learned yet, the AI checks the screen)
        self._expecting = False
        self._expected_terminal: int | None = None
        self._expected_policy: int | None = None  # its completes_goal is on trial
        # its instance templates: the terminal counts only with the instance shown
        self._expected_instance: tuple[str, ...] = ()
        self._content: str | None = None  # previous observation's scroll_content
        self._content_moved = False
        self._held_transition: tuple[int, RecipeStep] | None = None
        # closed-list queries (engine/query.py)
        self._query: QueryKind | None = None
        self._query_row: int | None = None
        self._query_result: dict[str, Any] | None = None
        self._queried = False
        self._resume: Resume | None = None
        self._visit_queries: list[QueryKind] = []
        self._query_line: str | None = None
        self._ai_lines: list[str] = []  # AI call summaries not yet popped (CLI)
        self._last_action: Action | None = None  # last emitted action
        # (action key, consecutive failed reports of that same action)
        self._exec_failures: tuple[str, int] | None = None
        self._stuck: str | None = None  # "execution keeps failing" reason

    # ---- public API ------------------------------------------------------------------

    def next_step(self, obs: Observation) -> Action:
        self._check_open()
        if obs.device_info is not None:  # profile first: the AI sees the apps now
            self._store.upsert_device(self.device_id, obs.device_info)
        self._settle_query()
        self._failed_now = set()
        ctx = observe(obs, self._store, self._config)
        if self._stuck is not None:  # no extra penalty: report() already counted
            current = ctx if isinstance(ctx, ObsContext) else None
            return self._terminal("failed", "atlas", self._stuck, current)
        if self._steps >= self._config.max_steps:
            current = ctx if isinstance(ctx, ObsContext) else None
            return self._terminal(
                "failed", "atlas", "max_steps", current, penalise=True
            )
        if isinstance(ctx, str):  # invalid dump or loading: nothing stored
            return self._emit(Action(type="wait", source="atlas", reason=ctx))
        hint = self._learn(ctx)
        action = self._decide(ctx, hint)
        self._ident, self._state, self._name = ctx.ident, ctx.state, ctx.name
        self._content = ctx.content
        return action

    def pop_ai_calls(self) -> list[str]:
        """One-line summaries (secrets masked) of the AI calls since the last pop."""
        lines, self._ai_lines = self._ai_lines, []
        return lines

    def report(self, outcome: Outcome) -> None:
        self._check_open()
        if self._last_row is None or self._answer_query(outcome):
            return
        self._count_exec_failure(outcome)
        pending = self._pending
        if pending is not None and pending.row_id != self._last_row:
            pending = None
        if outcome.ok:
            self._store.update_run_step(self._last_row, executed=True)
            if pending is not None:
                self._ledger.mark(pending)
            return
        self._store.update_run_step(
            self._last_row, executed=False, outcome_error=outcome.error
        )
        if pending is not None:  # not executed: counted here, never as "unchanged"
            self._pending = None
            self._recipe = None
            self._ledger.unmark(pending.row_id)
            self._fail_policy(pending.policy_id)
            self._failed_pairs.add((pending.policy_id, pending.screen_id))
            self._fail_hint = f"execution failed: {outcome.error or 'unknown error'}"

    def finish(self, status: Literal["done", "aborted", "failed"]) -> None:
        """End the run. Repeating the final status is a no-op; another one raises."""
        if self.status != "running":
            if status == self.status:
                return
            raise RunFinishedError(f"run {self.id} is already {self.status}")
        pending = self._pending  # cleared if reported failed
        if (
            status == "done"
            and pending is not None
            and pending.row_id == self._last_row
        ):
            self._ledger.mark(pending)  # the caller declares done after executing it
        self._close(status)

    def provide(self, variables: Mapping[str, VariableValue]) -> None:
        """Add variables (after need_variable): the AI is asked again on this screen."""
        self._check_open()
        self._variables.update(variables)
        self._store.update_run_variables(self.id, serve.mask_variables(self._variables))
        self._recipe = None
        self._provided_on = self._ident

    def _count_exec_failure(self, outcome: Outcome) -> None:
        """The same action failing MAX_SAME_EXEC_FAILURES times in a row: the next
        next_step ends the run (e.g. MIUI refusing input injection every time)."""
        if outcome.ok or self._last_action is None:
            self._exec_failures = None
            return
        key = action_key(self._last_action)
        prev = self._exec_failures
        count = prev[1] + 1 if prev is not None and prev[0] == key else 1
        self._exec_failures = (key, count)
        if count >= MAX_SAME_EXEC_FAILURES:
            error = outcome.error or "unknown error"
            redact = serve.secret_redactor(self._variables)
            self._stuck = STUCK_PREFIX + (redact(error) if redact else error)[:120]

    # ---- learning --------------------------------------------------------------------

    def _learn(self, ctx: ObsContext) -> str | None:
        """Learn from the pending action; update loop streak. Returns an AI hint."""
        pending, self._pending = self._pending, None
        # an edge kept across an AI "loading" answer (tap → loading → screen)
        self._transition_from, self._held_transition = self._held_transition, None
        if self._transition_from is not None and ctx.screen is not None:
            self._record_transition(ctx.screen.id)
        exempt = pending is not None and pending.step.type in NO_CHANGE_TYPES
        # whatever the step type, but a list that moved is progress
        self._content_moved = ctx.content != self._content
        # typing changed a field's text (a hint shown as text hides it from state)
        typed = (
            pending is not None
            and pending.step.type == "type_text"
            and ctx.fields != pending.fields
        )
        queried, self._queried = self._queried, False
        if (
            ctx.ident == self._ident
            and ctx.state == self._state
            and not self._content_moved
            and not typed
        ):
            if not queried:  # a query never changes the screen: not a loop
                self._streak += 1
        else:
            self._streak = 1
        if ctx.ident != self._ident:  # a new screen visit
            self._visit_queries = []
        if self._ident is not None and ctx.ident != self._ident:
            self._previous_name = self._name
        fail_hint, self._fail_hint = self._fail_hint, None
        if pending is None:
            return fail_hint
        moved = ctx.ident != pending.ident or ctx.state != pending.state
        if moved or exempt or typed:
            self._ledger.mark(pending)
            self._transition_from = (pending.screen_id, pending.step)
            if ctx.screen is not None:
                self._record_transition(ctx.screen.id)
            return None
        self._ledger.unmark(pending.row_id)  # even if reported ok: it did nothing
        self._failed_pairs.add((pending.policy_id, pending.screen_id))
        self._fail_policy(pending.policy_id)
        self._recipe = None
        return "screen unchanged"

    def _record_transition(self, to_screen: int) -> None:
        if self._transition_from is None:
            return
        from_id, step = self._transition_from
        self._transition_from = None
        if from_id != to_screen:
            self._store.record_transition(from_id, to_screen, self.goal, step)

    # ---- decision --------------------------------------------------------------------

    def _decide(self, ctx: ObsContext, hint: str | None) -> Action:
        provided_on, self._provided_on = self._provided_on, None
        if provided_on is not None and provided_on == ctx.ident:
            self._recipe = None  # even if a policy exists: it lacked these variables
            return self._ask(ctx, "variables added")
        resume, self._resume = self._resume, None
        if resume is not None and resume.ident == ctx.ident:  # after a query
            return self._resume_query(ctx, resume)
        recipe = self._recipe
        looping = self._streak >= self._config.loop_threshold
        if recipe is not None:
            if recipe.pos >= len(recipe.steps):
                self._recipe = None
                same = ctx.screen_id == recipe.screen_id
                if recipe.completes_goal or recipe.claims_goal:  # last step executed
                    self._expecting = True
                    learned = recipe.completes_goal
                    self._expected_terminal = recipe.terminal if learned else None
                    self._expected_policy = recipe.policy_id if learned else None
                    self._expected_instance = recipe.instance if learned else ()
                elif same and recipe.scope == "goal" and not looping:
                    return self._extend(ctx, recipe)
            elif ctx.screen_id == recipe.screen_id:
                if recipe.check_instance and not self._instance_ok(
                    recipe.instance, ctx
                ):  # same screen, another instance (e.g. another conversation)
                    self._recipe = None
                    mismatch = mismatch_hint(recipe.instance)
                    return self._ask(ctx, serve.join_hints(hint, mismatch))
                return self._serve(ctx)
            else:
                self._recipe = None  # popup or error screen: re-evaluate
        if self._expecting:  # never a blind goal replay while verifying the goal
            return self._verify_goal(ctx, hint, looping)
        if looping:
            return self._ask(ctx, "loop")
        if ctx.screen is not None:
            policy = self._store.get_policy(self.goal, ctx.screen.id)
            failed = (
                policy is not None and (policy.id, ctx.screen_id) in self._failed_pairs
            )
            if not failed and self._served_here(policy, ctx):  # a cycle: never redo
                return self._ask(ctx, serve.join_hints(hint, ALREADY_SERVED_HINT))
            mismatch = self._instance_mismatch(policy, ctx)
            if mismatch is not None:  # another instance shown: never replay
                return self._ask(ctx, serve.join_hints(hint, mismatch))
            if self._replayable(policy, ctx):
                assert policy is not None
                return self._replay(ctx, policy)
        return self._ask(ctx, hint)

    # ---- serving ---------------------------------------------------------------------

    def _serve(self, ctx: ObsContext, fresh: serve.Fresh | None = None) -> Action:
        """Serve the current recipe step. `fresh`: nodes the AI just designated."""
        recipe = self._recipe
        assert recipe is not None and ctx.screen is not None
        pos = recipe.pos
        step = recipe.steps[pos]
        source: Source = "ai" if fresh is not None else recipe.source
        target: Target | None = None
        if fresh is not None and pos in fresh:
            node, selector = fresh[pos]
            target = serve.node_target(node, selector, ctx.obs.screen_size)
        elif step.selectors:
            found = serve.resolve_first(step.selectors, ctx, self._variables)
            if found is None:
                if fresh is not None:  # even the AI's answer can't be resolved
                    self._fail_policy(recipe.policy_id)
                    self._recipe = None
                    return self._terminal("failed", "atlas", "selector not found", ctx)
                if self._can_rescroll(recipe):  # target not visible yet: swipe again
                    recipe.scrolls += 1
                    swipe = recipe.steps[pos - 1]
                    return self._emit_step(ctx, recipe, pos - 1, swipe, None, source)
                return self._repair(ctx)
            target = serve.node_target(found[1], found[0], ctx.obs.screen_size)
        elif step.rel_point is not None:
            target = Target(rel_point=step.rel_point)
        action = self._emit_step(ctx, recipe, pos, step, target, source)
        if action.type != "need_variable":
            recipe.pos += 1
            self._mark_served(recipe)
        return action

    def _can_rescroll(self, recipe: Recipe) -> bool:
        """Scroll-until-visible: previous step a swipe, list still moving, bounded."""
        return (
            recipe.pos > 0
            and recipe.steps[recipe.pos - 1].type == "swipe"
            and self._content_moved
            and recipe.scrolls < self._config.max_scrolls
        )

    def _emit_step(
        self,
        ctx: ObsContext,
        recipe: Recipe,
        pos: int,
        step: RecipeStep,
        target: Target | None,
        source: Source,
    ) -> Action:
        """Turn a recipe step into an Action, record it and make it pending."""
        assert ctx.screen is not None
        reason = f"{ctx.screen.name} — step {pos + 1}/{len(recipe.steps)}"
        bad_file = serve.file_problem(step, self._variables, source)
        if bad_file is not None:  # push_file without a File variable: run fails
            problem, penalise = bad_file
            self._recipe = None
            if penalise:
                self._fail_policy(recipe.policy_id)
            return self._terminal("failed", "atlas", problem, ctx)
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
            step,
            recipe.policy_id,
            recipe.scope,
            self._last_row,
            ctx.screen.id,
            ctx.ident,
            ctx.state,
            ctx.fields,
        )
        self._history.append(serve.history_line(ctx.screen.name, step))
        self._history = self._history[-HISTORY_SIZE:]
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
        self._last_action = action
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
        *,
        penalise: bool = False,
    ) -> Action:
        """Return done/failed and end the run.

        `penalise`: the run got stuck (max_steps, impossible), so the last recipe
        started in this run takes a failure (only if it belongs to the current
        screen) and a stuck policy gets deactivated.
        """
        last = self._last_recipe
        if (
            penalise
            and last is not None
            and ctx is not None
            and last[1] == ctx.screen_id
            and last[0] not in self._failed_now  # already failed by this call
        ):
            self._fail_policy(last[0])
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
        """End the run; done/aborted confirm the executed policies, failed nothing."""
        self.status = status
        self._recipe = None
        if status in ("done", "aborted"):
            self._store.confirm_policies(self._ledger.policy_ids())
        last_goal = self._ledger.last_goal_policy()
        if status == "done" and last_goal is not None:
            self._store.mark_completes_goal(last_goal)
        self._store.set_run_status(self.id, status)

    # ---- misc ------------------------------------------------------------------------

    def _fail_policy(self, policy_id: int | None) -> None:
        """Count a failure; too many in a row deactivate the policy. None (a
        serve-only recipe): nothing stored, nothing to count."""
        if policy_id is None:
            return
        self._failed_now.add(policy_id)
        self._store.record_policy_failure(
            policy_id, self._config.max_consecutive_failures
        )

    def _check_open(self) -> None:
        if self.status != "running":
            raise RunFinishedError(f"run {self.id} is {self.status}")
