"""One execution of a goal on a device: observe → decide → learn, one action at a time."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from adb_atlas.ai.schema import Navigator
from adb_atlas.contract import (
    Action,
    GenerateSpec,
    MissingVariable,
    Observation,
    Outcome,
    QueryKind,
    ResolvableSpec,
    RunStatus,
    Secret,
    VariableValue,
)
from adb_atlas.engine import serve
from adb_atlas.engine.adjusting import Adjusting, AdjustState, KeptAdjust
from adb_atlas.engine.discover import ALREADY_SERVED_HINT, Discovery
from adb_atlas.engine.generation import Generation
from adb_atlas.engine.instances import Instances
from adb_atlas.engine.observe import UNREADABLE, Patience
from adb_atlas.engine.query import Queries
from adb_atlas.engine.replay import Replays
from adb_atlas.engine.serving import Serving
from adb_atlas.engine.state import Ledger, ObsContext, Pending, Recipe, Resume
from adb_atlas.instance import InstanceNode, mismatch_hint
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.selector import make_strict

if TYPE_CHECKING:
    from adb_atlas.atlas import AtlasConfig

# action types after which an unchanged screen is expected (not a failure); a swipe
# may hit the end of a list; a query only asks the phone something
# an adjust action (task 22) changes a value its own loop reads, maybe nothing else
NO_CHANGE_TYPES = frozenset(
    {"wait", "push_file", "need_variable", "swipe", "query", "adjust"}
)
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


def expected_instance(recipe: Recipe) -> tuple[InstanceNode, ...]:
    """What the terminal screen of a goal-completing recipe must show. A replayed
    recipe checked its instance before each step: nothing more. Otherwise its
    templates; the nodes only when the terminal is the recipe's own screen (a
    node selector designates a node of that screen)."""
    if recipe.check_instance:
        return ()
    if recipe.terminal == recipe.screen_id:
        return recipe.instance
    return tuple(InstanceNode(template=n.template) for n in recipe.instance)


class Run(Serving, Adjusting, Discovery, Generation, Queries, Replays, Instances):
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
        entity_vars: Sequence[str] = (),
        resolvables: Sequence[ResolvableSpec] = (),
        generate: Sequence[GenerateSpec] = (),
    ) -> None:
        self.id = run_id
        self.device_id = device_id
        self.goal = goal
        self.status: RunStatus = "running"
        self._variables: dict[str, VariableValue] = dict(variables)
        # variables identifying an entity (contact, profile...), per the caller
        self._entity_vars: tuple[str, ...] = tuple(dict.fromkeys(entity_vars))
        # inputs the caller can supply on request (task 17), by name
        self._resolvables: dict[str, ResolvableSpec] = {
            spec.name: spec for spec in resolvables
        }
        # variables Atlas may create itself (task 21, engine/generation.py)
        self._generate_specs: dict[str, GenerateSpec] = {g.name: g for g in generate}
        self._generated: dict[str, VariableValue] = {}
        self._regenerations: dict[str, int] = {}
        self._gen_asked: set[str] = set()
        self._just_generated: set[str] = set()
        self._generated_history: dict[str, list[VariableValue]] = {}
        self._retired_secrets: list[Secret] = []
        self._typed_on: dict[str, str] = {}
        # need_variable emitted in this run: name → (what was asked, screen ident);
        # a type_text of that name learned on that screen stores it (stable names)
        self._needs: dict[str, tuple[MissingVariable, str | None]] = {}
        # a replayed step lacked this variable: provide() resumes the recipe there
        self._need_resume: str | None = None
        self._config = config
        self._store = store
        self._nav = navigator
        self._patience = Patience()
        self._steps = 0
        self._recipe: Recipe | None = None
        # goal recipe interrupted (left mid-way for an obstacle): resumed at its
        # position when its screen returns, dropped once another goal recipe starts
        self._suspended: Recipe | None = None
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
        # (goal policy, screen) served in this run → (steps executed, total)
        self._served_pairs: dict[tuple[int, int], tuple[int, int]] = {}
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
        self._expected_instance: tuple[InstanceNode, ...] = ()
        self._reworded = False  # the last step changed a text of the same screen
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
        # adjust step being served (task 22, engine/adjusting.py)
        self._adjust: AdjustState | None = None
        self._adjust_idle = 0  # adjusts ended without an action in this next_step
        self._displays: dict[tuple[int, str, str], str | None] = {}
        self._display_saw: dict[tuple[int, str, str], str] = {}
        self._display_ok: set[tuple[int, str, str]] = set()
        self._display_retried: set[tuple[int, str, str]] = set()
        self._display_of: dict[tuple[int, str, str], int] = {}
        # adjusts done or put off on this screen, until another goal step worked
        self._kept: dict[tuple[str, str], KeptAdjust] = {}
        self._kept_screen: int | None = None
        self._kept_lost: dict[tuple[str, str], int] = {}
        self._kept_failed: dict[tuple[str, str], RecipeStep] = {}
        self._kept_left = False  # another goal step made that screen change

    # ---- public API ------------------------------------------------------------------

    def next_step(self, obs: Observation) -> Action:
        self._check_open()
        if obs.device_info is not None:  # profile first: the AI sees the apps now
            self._store.upsert_device(self.device_id, obs.device_info)
        self._settle_query()
        self._failed_now = set()
        self._adjust_idle = 0
        ctx = self._patience.observe(obs, self._store, self._config)
        if self._stuck is not None:  # no extra penalty: report() already counted
            current = ctx if isinstance(ctx, ObsContext) else None
            return self._terminal("failed", "atlas", self._stuck, current)
        if self._steps >= self._config.max_steps:
            current = ctx if isinstance(ctx, ObsContext) else None
            return self._terminal(
                "failed", "atlas", "max_steps", current, penalise=True
            )
        if self._patience.exhausted:
            return self._terminal("failed", "atlas", UNREADABLE)
        if isinstance(ctx, str):  # invalid dump or loading: nothing stored
            return self._emit(Action(type="wait", source="atlas", reason=ctx))
        hint = self._learn(ctx)
        if self._need_resume is not None:  # asked, never provided: re-evaluate
            self._need_resume = None
            self._recipe = None
        action = self._decide(ctx, hint)
        self._leave_kept(ctx)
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
        error = self._redact(outcome.error) if outcome.error else outcome.error
        self._store.update_run_step(self._last_row, executed=False, outcome_error=error)
        if pending is not None:  # not executed: counted here, never as "unchanged"
            self._pending = None
            self._recipe = None
            self._ledger.unmark(pending.row_id)
            self._fail_policy(pending.policy_id)
            self._failed_pairs.add((pending.policy_id, pending.screen_id))
            self._fail_hint = f"execution failed: {error or 'unknown error'}"

    def finish(
        self, status: Literal["done", "aborted", "failed"], *, learn: bool = True
    ) -> None:
        """End the run. Repeating the final status is a no-op; another one raises.

        "aborted" confirms the steps already run (your guard blocked the next one).
        `learn=False`: a person cancelled, maybe because the path was wrong; none
        of its steps is confirmed."""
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
        self._close(status, learn=learn)

    def provide(self, variables: Mapping[str, VariableValue]) -> None:
        """Add variables (after need_variable). A plain str for a secret input (an
        otp_* / password kind, a need marked secret) is wrapped as a Secret.

        A replayed recipe that lacked the variable resumes at its step without
        the AI; otherwise the AI is asked again on this screen."""
        self._check_open()
        given = {
            name: self._as_secret(name, value) for name, value in variables.items()
        }
        for name, value in given.items():  # a replaced Secret stays masked
            self._retire(name, value)
        self._forget_adjusted(
            {n for n, value in given.items() if self._variables.get(n) != value}
        )
        self._variables.update(given)
        for name in given:  # the caller's value: no longer one Atlas created
            self._generated.pop(name, None)
        self._store.update_run_variables(self.id, serve.mask_variables(self._variables))
        resume, self._need_resume = self._need_resume, None
        if resume is not None and resume in given and self._recipe is not None:
            return  # the stored recipe already knows what to do with it
        self._recipe = None
        self._suspended = None
        self._provided_on = self._ident

    def _as_secret(self, name: str, value: VariableValue) -> VariableValue:
        if not isinstance(value, str):
            return value
        asked = self._needs.get(name)
        spec = self._resolvables.get(name)
        gen = self._generate_specs.get(name)
        secret = (
            (asked is not None and asked[0].secret)
            or (spec is not None and spec.secret)
            or (gen is not None and gen.secret)
        )
        return Secret(value) if secret else value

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
            error = self._redact(outcome.error or "unknown error")
            self._stuck = STUCK_PREFIX + error[:120]

    def _redact(self, text: str) -> str:
        """Secret values (and their JSON-escaped forms) masked, before storage."""
        redact = serve.secret_redactor(self._masking())
        return redact(text) if redact else text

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
        # the touched element shows another label (Follow → Following)
        relabelled = (
            pending is not None
            and ctx.ident == pending.ident
            and ctx.state == pending.state
            and ctx.relabelled(pending.touched)
        )
        # a title or a message changed, the structure did not (next page of a tour)
        reworded = pending is not None and ctx.texts != pending.texts
        queried, self._queried = self._queried, False
        # a switch turned, a field filled: the step worked, never "screen unchanged"
        switched = pending is not None and ctx.state != pending.state
        self._reworded = reworded or switched or (queried and self._reworded)
        if (
            ctx.ident == self._ident
            and ctx.state == self._state
            and not self._content_moved
            and not typed
            and not relabelled
            and not reworded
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
        if pending.scope == "goal" and pending.step.type != "adjust":
            self._kept_left = ctx.ident != pending.ident
            here = ctx.screen_id == self._kept_screen  # not a popup, elsewhere...
            if (here and (moved or typed or relabelled)) or self._before_adjust():
                self._cross_kept()
        if relabelled:
            self._make_strict(pending)
        if moved or exempt or typed or relabelled or reworded:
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

    def _make_strict(self, pending: Pending) -> None:
        """The step changed its own element's label: replayed only under the label it
        had, in any language, or a run finding it done already would undo it."""
        touched = pending.touched
        assert touched is not None
        for sel in pending.step.selectors:
            make_strict(sel, touched.label, touched.own_label, self._variables)
        if pending.policy_id is not None:
            stored = serve.redact_step(pending.step, self._masking())
            self._store.mark_strict(pending.policy_id, stored)

    def _before_adjust(self) -> bool:
        """The step just executed comes right before an adjust in its recipe: a tab
        or field to select, even when the dump does not show it did anything."""
        recipe = self._recipe
        return (
            recipe is not None
            and recipe.pos < len(recipe.steps)
            and recipe.steps[recipe.pos].type == "adjust"
        )

    def _record_transition(self, to_screen: int) -> None:
        if self._transition_from is None:
            return
        from_id, step = self._transition_from
        self._transition_from = None
        if from_id != to_screen:
            stored = serve.redact_step(step, self._masking())
            self._store.record_transition(from_id, to_screen, self.goal, stored)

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
        if recipe is not None and recipe.pos >= len(recipe.steps):
            self._recipe = None
            same = ctx.screen_id == recipe.screen_id
            if recipe.completes_goal or recipe.claims_goal:  # last step executed
                self._expecting = True
                learned = recipe.completes_goal
                self._expected_terminal = recipe.terminal if learned else None
                self._expected_policy = recipe.policy_id if learned else None
                self._expected_instance = expected_instance(recipe) if learned else ()
            elif same and recipe.scope == "goal" and not looping:
                return self._extend(ctx, recipe)
            recipe = None
        suspended = self._suspended
        if (
            recipe is None
            and suspended is not None
            and ctx.screen_id == suspended.screen_id
            and not looping
        ):  # back from an obstacle: resume at its position (R2), never restart
            self._suspended = None
            self._recipe = recipe = suspended
        if recipe is not None:
            if ctx.screen_id == recipe.screen_id:
                if not self._instance_kept(recipe, ctx):
                    # same screen, another instance (e.g. another conversation):
                    # every goal step after the first, learned or replayed, and
                    # on resume after an obstacle
                    self._recipe = None
                    mismatch = mismatch_hint(recipe.instance)
                    return self._ask(ctx, serve.join_hints(hint, mismatch))
                return self._serve(ctx)
            self._recipe = None  # popup or error screen: re-evaluate
            # position 0 too when its adjusts are being read again (task 22)
            begun = recipe.pos > 0 or recipe.adjusts.passes > 0
            if recipe.scope == "goal" and begun and recipe.pos < len(recipe.steps):
                self._suspended = recipe  # kept until another goal recipe starts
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
                # R1: served only, the first-visit recipe is never overwritten
                assert policy is not None
                done, total = self._served_pairs[(policy.id, ctx.screen.id)]
                served = f"{ALREADY_SERVED_HINT}: {done} of {total} steps executed"
                hint = serve.join_hints(hint, served)
                return self._ask(ctx, hint, serve_only=True)
            mismatch = self._instance_mismatch(policy, ctx)
            if mismatch is not None:  # another instance shown: never replay
                return self._ask(ctx, serve.join_hints(hint, mismatch))
            if self._replayable(policy, ctx):
                assert policy is not None
                return self._replay(ctx, policy)
        return self._ask(ctx, hint)

    # ---- misc ------------------------------------------------------------------------

    def _check_open(self) -> None:
        if self.status != "running":
            raise RunFinishedError(f"run {self.id} is {self.status}")
