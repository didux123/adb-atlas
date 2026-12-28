"""AI side of a run: consult the navigator, store what it teaches, repair recipes."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from adb_atlas.ai.schema import (
    Navigator,
    NavigatorError,
    NavigatorRequest,
    NavigatorResponse,
    generated_error,
)
from adb_atlas.contract import (
    Action,
    GenerateSpec,
    MissingVariable,
    ResolvableSpec,
    VariableValue,
)
from adb_atlas.engine import ai_log, serve
from adb_atlas.engine.needs import as_secret_need, derived_need
from adb_atlas.engine.state import Ledger, ObsContext, Recipe, Resume
from adb_atlas.instance import (
    InstanceNode,
    NodeLike,
    instance_error,
    invalid_templates,
    unknown_names,
)
from adb_atlas.knowledge.store import AtlasStore, PolicyRecord, ScreenRecord
from adb_atlas.recipe import RecipeStep
from adb_atlas.templates import placeholders

if TYPE_CHECKING:
    from adb_atlas.atlas import AtlasConfig

log = logging.getLogger(__name__)

HISTORY_SIZE = 10
EXTEND_HINT = "recipe finished, screen unchanged — what next?"
REWORDED_HINT = (
    "the step worked: same screen, now changed — is the goal reached, or what next?"
)
QUERY_LIMIT_HINT = "query limit reached / already answered — see history, act now"
GOAL_CHECK_HINT = "the steps meant to reach the goal were executed — is it reached?"
ALREADY_SERVED_HINT = (
    "this screen's recipe was already executed in this run (see history)"
)
NOT_DISMISSAL = (
    "is_obstacle ignored: not a dismissal (only tap/long_press/back/wait, "
    f"at most {serve.MAX_DISMISS_STEPS} steps, no goal_reached, on a screen "
    "stored as an obstacle or new): goal scope"
)


def is_dismissal(
    resp: NavigatorResponse, steps: list[RecipeStep], ctx: ObsContext
) -> bool:
    """An answer learned as a global obstacle recipe (task 19): the AI says
    obstacle, not goal_reached, its steps only dismiss, and the screen is stored
    as an obstacle or new (described now: stored with the AI's is_obstacle).
    A known non-obstacle screen never gets a global policy. Otherwise it is a
    goal answer (the screen's stored is_obstacle is kept as it is)."""
    screen_obstacle = ctx.screen is None or ctx.screen.is_obstacle
    return (
        resp.is_obstacle
        and not resp.goal_reached
        and screen_obstacle
        and serve.dismissal_only(steps)
    )


@dataclass
class _Retry:
    """The AI's answer was unusable: ask once more with this hint."""

    hint: str
    failure: str


Consulted = Action | tuple[NavigatorResponse, list[RecipeStep], serve.Fresh]


class Discovery:
    """Mixin of `Run`: everything that involves asking the AI."""

    goal: str
    _config: AtlasConfig
    _store: AtlasStore
    _nav: Navigator
    _variables: dict[str, VariableValue]
    _recipe: Recipe | None
    _history: list[str]
    _previous_name: str | None
    _transition_from: tuple[int, RecipeStep] | None
    _held_transition: tuple[int, RecipeStep] | None
    _last_recipe: tuple[int | None, int] | None
    _ledger: Ledger
    _expecting: bool
    _expected_terminal: int | None
    _expected_policy: int | None
    _expected_instance: tuple[InstanceNode, ...]
    _failed_pairs: set[tuple[int, int]]
    _suspended: Recipe | None
    _entity_vars: tuple[str, ...]
    _resolvables: dict[str, ResolvableSpec]
    _generate_specs: dict[str, GenerateSpec]
    _generated: dict[str, VariableValue]
    _needs: dict[str, tuple[MissingVariable, str | None]]
    _touched: set[int]
    _steps: int
    id: str
    _ai_lines: list[str]

    if TYPE_CHECKING:  # provided by the Queries / Instances mixins and Run

        def _redact(self, text: str) -> str: ...
        def _kept_adjusts(
            self, ctx: ObsContext, screen_id: int, steps: list[RecipeStep]
        ) -> tuple[list[RecipeStep], bool]: ...
        def _accept_generated(self, resp: NavigatorResponse) -> None: ...
        def _masking(self) -> dict[str, VariableValue]: ...
        def _pin_instance(self, recipe: Recipe, ctx: ObsContext) -> None: ...
        def _instance_ok(self, nodes: Iterable[NodeLike], ctx: ObsContext) -> bool: ...
        def _goal_instance(
            self,
            ctx: ObsContext,
            known: Iterable[NodeLike],
            resp: NavigatorResponse,
            steps: Iterable[RecipeStep],
        ) -> list[InstanceNode]: ...

        def _apps_for_ai(self) -> tuple[list[str] | None, int]: ...
        def _missing_package(self, steps: Any) -> str | None: ...
        def _query_refused(self, kind: Any) -> bool: ...
        def _take_query_result(self) -> dict[str, Any] | None: ...
        def _serve_query(
            self, ctx: ObsContext, resp: NavigatorResponse, query: Any, resume: Resume
        ) -> Action: ...

    def _known_screen(self, ctx: ObsContext, resp: NavigatorResponse) -> ScreenRecord:
        """Store the screen the AI just described, and the transition that led to it."""
        if ctx.screen is None:
            ctx.screen = self._store.upsert_screen(
                ctx.fp,
                ctx.obs.package,
                ctx.obs.activity,
                # an AI may echo a secret it read on the screenshot
                name=self._redact(resp.screen_name),
                description=self._redact(resp.screen_description),
                is_obstacle=resp.is_obstacle,
                thumbnail=serve.thumbnail(ctx.obs.screenshot),
                elements=serve.elements(ctx.root, self._masking()),
                locale=ctx.obs.locale,
                app_version=ctx.obs.app_version,
            )
        if (  # sticky (task 18): a later "false" never clears it
            resp.is_app_home
            and not resp.is_obstacle
            and not resp.screen_instance
            and not ctx.screen.is_home
            and not ctx.screen.is_obstacle  # a stored obstacle stays one
            and not self._instance_screen(ctx.screen)
        ):
            self._store.set_screen_home(ctx.screen.id, True)
            ctx.screen = replace(ctx.screen, is_home=True)
        self._record_transition(ctx.screen.id)
        return ctx.screen

    def _instance_screen(self, screen: ScreenRecord) -> bool:
        """A screen specific to a variable instance (a conversation): never home."""
        fx = self._store.goal_side_effect_steps(screen.package)
        return screen.id in fx.instance_screens

    def _consult(self, ctx: ObsContext, hint: str | None, resume: Resume) -> Consulted:
        """Ask the AI; terminal answers and queries come back as an Action, recipes
        as steps. `resume`: how to ask again after a query. Every decide is logged."""
        apps = self._apps_for_ai()
        answer = self._take_query_result()  # used once
        failure = ""
        base = hint  # a refused query adds to it, never replaces it
        for last in (False, True):
            req = self._request(ctx, hint, apps, answer)
            step_idx, started = self._steps, time.monotonic()
            if hasattr(self._nav, "last_call"):  # never log a previous call's trace
                try:
                    self._nav.last_call = None  # type: ignore[attr-defined]
                except AttributeError:
                    pass
            try:
                resp = self._nav.decide(req)
            except NavigatorError as exc:
                self._log_ai_call(req, None, "error", str(exc), step_idx, started)
                return self._terminal("failed", "atlas", str(exc), ctx)
            verdict = self._judge(ctx, resp, base, resume, last=last)
            if isinstance(verdict, _Retry):
                self._log_ai_call(
                    req, resp, "invalid", verdict.failure, step_idx, started
                )
                hint, failure = verdict.hint, verdict.failure
                continue
            note = None  # an obstacle answer downgraded to goal scope is logged
            if not isinstance(verdict, Action) and resp.is_obstacle:
                note = None if is_dismissal(resp, verdict[1], ctx) else NOT_DISMISSAL
            self._log_ai_call(req, resp, "ok", note, step_idx, started)
            self._accept_generated(resp)  # task 21: text values the AI created
            if not isinstance(verdict, Action):
                self._drop_stale_displays(resp, verdict[1])
            return verdict
        return self._terminal("failed", "atlas", failure, ctx)

    def _judge(
        self,
        ctx: ObsContext,
        resp: NavigatorResponse,
        base: str | None,
        resume: Resume,
        *,
        last: bool,
    ) -> Consulted | _Retry:
        """Act on one AI answer, or say why it must be asked again (`last`: it
        will not be)."""
        bad = invalid_templates(resp.instance_templates(), set(self._variables))
        if bad:  # screen_instance must name the run's variables only
            unknown = unknown_names(bad)
            if last and unknown and self._generate_specs.keys().isdisjoint(unknown):
                return self._ask_instance(ctx, unknown[0], resp)  # task 23
            error = instance_error(bad)
            return _Retry(
                serve.join_hints(base, error), f"invalid AI response: {error}"
            )
        error = generated_error(resp, list(self._generate_specs.values()))
        if error is not None:  # task 21: invalid generated values
            return _Retry(
                serve.join_hints(base, error), f"invalid AI response: {error}"
            )
        if resp.is_loading:  # keep the edge that led here for the real screen
            self._held_transition = self._transition_from
            return self._emit(Action(type="wait", source="ai", reason="loading"), ctx)
        if resp.impossible_reason:
            return self._terminal(
                "failed", "ai", resp.impossible_reason, ctx, penalise=True
            )
        if resp.goal_reached and not resp.actions:  # _close marks the last policy
            last = self._ledger.last_goal_policy()
            if last is not None:  # this screen proves the goal reached
                screen = self._known_screen(ctx, resp)
                self._store.set_terminal_screen(last, screen.id)
            return self._terminal("done", "ai", "goal reached", ctx)
        query = next((a for a in resp.actions if a.type == "query"), None)
        if query is not None:  # information, never learned: only the query
            if not self._query_refused(query.query):
                return self._serve_query(ctx, resp, query, resume)
            # an invalid answer
            return _Retry(
                serve.join_hints(base, QUERY_LIMIT_HINT), "query limit reached"
            )
        missing = self._missing_package(resp.actions)
        if missing is not None:
            hint = f"package not installed: {missing}"
            return _Retry(hint, hint)
        secrets = {n for n, spec in self._generate_specs.items() if spec.secret}
        converted = serve.convert_response(resp, ctx, self._variables, secrets)
        if isinstance(converted, str):
            return _Retry(converted, f"invalid AI response: {converted}")
        if len(converted[0]) < len(resp.actions) and resp.goal_reached:
            # swipes capped (task 21): the dropped steps were meant to reach it
            resp = resp.model_copy(update={"goal_reached": False})
        self._attach_needs(converted[0], ctx)
        self._derive_needs(*converted, resp.screen_name)
        return resp, *converted

    def _ask_instance(
        self, ctx: ObsContext, name: str, resp: NavigatorResponse
    ) -> Action:
        """The screen is specific to a variable nobody gave: asked to the caller,
        then the AI decides again (provide())."""
        missing = MissingVariable(
            name=name, description=f"which one is meant (screen: {resp.screen_name})"
        )
        return self._emit(
            Action(
                type="need_variable",
                missing=missing,
                source="ai",
                screen_id=ctx.screen_id,
                reason=f"unknown variable {name}",
            ),
            ctx,
        )

    def _derive_needs(
        self, steps: list[RecipeStep], fresh: serve.Fresh, screen_name: str
    ) -> None:
        """Task 23: a step using a variable nobody gave keeps what to ask, from its
        use (the first such name; `_missing` asks the others alike). So does one
        using a password or code Atlas created: another run may have to ask it."""
        secret = {n for n in self._generated if self._generate_specs[n].secret}
        known = self._variables.keys() - secret
        for step in steps:
            if step.need is not None or step.type == "need_variable":
                continue
            used = [step.file_var or ""]
            used += placeholders(step.text_template or "")
            if step.adjust is not None:
                used += placeholders(step.adjust.target_template)
            name = next((n for n in used if n and n not in known), None)
            if name is not None:
                need = derived_need(name, steps, fresh, screen_name)
                if name not in self._resolvables:  # else the caller says what it is
                    need = as_secret_need(need, self._generate_specs.get(name))
                step.need = need

    def _drop_stale_displays(
        self, resp: NavigatorResponse, steps: list[RecipeStep]
    ) -> None:
        """An invented value Atlas did not take: the `display` given with it is not
        the target's (asked again when the adjust is served)."""
        stale = {n for n, v in resp.generated.items() if self._variables.get(n) != v}
        for step in steps:
            if step.adjust is not None and not stale.isdisjoint(
                placeholders(step.adjust.target_template)
            ):
                step.adjust.display = None

    def _attach_needs(self, steps: list[RecipeStep], ctx: ObsContext) -> None:
        """Stable names (task 17): a type_text of an input asked on this screen by
        need_variable keeps what was asked, so a replay lacking it asks the
        caller again with the same name/kind/secret, without the AI."""
        for step in steps:
            if step.type != "type_text" or not step.text_template:
                continue
            for name in placeholders(step.text_template):
                asked = self._needs.get(name)
                if asked is not None and asked[1] == ctx.ident:
                    step.need = asked[0]
                    break

    def _log_ai_call(
        self,
        req: NavigatorRequest,
        resp: NavigatorResponse | None,
        outcome: ai_log.Outcome,
        error: str | None,
        step_idx: int,
        started: float,
    ) -> None:
        """One ai_calls row (redacted with the run's secrets) + a CLI summary line."""
        row = ai_log.ai_call_row(
            req=req,
            trace=getattr(self._nav, "last_call", None),
            resp=resp,
            outcome=outcome,
            error=error,
            step_idx=step_idx,
            model=getattr(self._nav, "model", None),
            latency_ms=int((time.monotonic() - started) * 1000),
            redact=serve.secret_redactor(self._masking()),
        )
        try:  # best-effort: the log never changes a run's outcome
            self._store.add_ai_call(self.id, **row)
        except Exception as exc:  # noqa: BLE001
            log.warning("ai_calls write failed: %s", type(exc).__name__)
        self._ai_lines.append(ai_log.summary_line(row))

    def _verify_goal(self, ctx: ObsContext, hint: str | None, looping: bool) -> Action:
        """A goal-completing recipe ended: Atlas, not the caller, decides done.

        A policy has ONE terminal screen, matched by screen id only (local state
        ignored): known limitation. Terminal screen → done without AI; an
        instance-specific recipe that did not check its instance before each
        step (repaired by the AI) also needs that instance shown there. Elsewhere a
        global obstacle policy may replay (closing a popup is harmless), but never
        a goal policy, which could repeat the action (re-send): the AI checks.
        """
        terminal = self._expected_terminal
        if (
            terminal is not None
            and ctx.screen_id == terminal
            and self._instance_ok(self._expected_instance, ctx)
        ):
            self._expecting = False
            return self._terminal("done", "atlas", "goal completed", ctx)
        if ctx.screen is not None and not looping:
            obstacle = self._store.get_policy(self.goal, ctx.screen.id, scope="global")
            if self._replayable(obstacle, ctx):
                return self._replay(ctx, obstacle)
        extra = "loop" if looping else hint
        return self._ask(
            ctx, f"{GOAL_CHECK_HINT}; {extra}" if extra else GOAL_CHECK_HINT
        )

    def _resume_query(self, ctx: ObsContext, resume: Resume) -> Action:
        """Ask the AI again as before the query (the answer now in the request)."""
        if resume.mode == "repair":
            self._recipe = resume.recipe
            return self._repair(ctx)
        if resume.mode == "extend":
            assert resume.recipe is not None
            return self._extend(ctx, resume.recipe)
        return self._ask(ctx, resume.hint, serve_only=resume.serve_only)

    def _ask(
        self, ctx: ObsContext, hint: str | None, *, serve_only: bool = False
    ) -> Action:
        """Consult the AI on this screen. `serve_only`: its answer is served for
        this visit and never stored (R1: a screen whose recipe was already
        executed in this run never gets its first-visit recipe overwritten)."""
        resume = Resume("ask", ctx.ident, hint, serve_only=serve_only)
        out = self._consult(ctx, hint, resume)
        if isinstance(out, Action):
            return out
        resp, steps, nodes = out
        screen = self._known_screen(ctx, resp)
        nodes = self._start_ai_recipe(
            ctx, screen.id, resp, steps, nodes, serve_only=serve_only
        )
        return self._serve(ctx, nodes)

    def _start_ai_recipe(
        self,
        ctx: ObsContext,
        screen_id: int,
        resp: NavigatorResponse,
        steps: list[RecipeStep],
        fresh: serve.Fresh,
        *,
        serve_only: bool = False,
    ) -> serve.Fresh:
        """Store the AI's recipe as the screen's policy and start serving it.
        Returns `fresh` at the positions of the served steps: the adjusts already
        done or put off on this screen that a goal answer does not repeat come
        first (task 22: read again before going on, and learned with it). When
        one of those is out of sight, or its control was reused for another value,
        the answer is served only: learned without it, it would submit another
        run's form without that value.

        Persist rule for instance-specific screens (tasks 15/16): the stored
        instance is the union of the existing goal policy's, the answer's and the
        automatic detection's (never losing a protection); a goal answer is
        stored only if that whole instance is shown. Otherwise (e.g. the app
        reopened another contact's conversation and the AI answers "back") it is
        served for this visit only, never stored over the policy. `serve_only`
        (R1): never stored either.
        """
        scope = "global" if is_dismissal(resp, steps, ctx) else "goal"
        # completes_goal is learned only once the resulting screen proves it
        claims = resp.goal_reached and scope == "goal"  # obstacles never complete
        existing: PolicyRecord | None = None
        nodes: list[InstanceNode] = []
        if scope == "goal":
            kept, hidden = self._kept_adjusts(ctx, screen_id, steps)
            serve_only = serve_only or hidden
            steps = [*kept, *steps]
            fresh = {len(kept) + i: f for i, f in fresh.items()}
            self._suspended = None  # another goal recipe starts
            existing = self._store.get_policy(self.goal, screen_id, scope="goal")
            if resp.is_obstacle and existing is not None and existing.success > 0:
                # the AI speaks of a popup, on a screen that is not one: this
                # answer never takes the place of a recipe that worked
                serve_only = True
            known = existing.instance_nodes if existing is not None else ()
            nodes = self._goal_instance(ctx, known, resp, steps)
        policy_id: int | None = None
        if not serve_only and self._instance_ok(nodes, ctx):
            policy = self._store.save_policy(
                goal=None if scope == "global" else self.goal,
                screen_id=screen_id,
                recipe=self._stored_steps(steps),
                scope=scope,
                instance_nodes=nodes,
            )
            policy_id = policy.id
            self._failed_pairs.discard((policy.id, screen_id))
            self._touched.add(policy.id)
        if scope == "goal" and self._expecting:  # the AI says: not reached yet
            if self._expected_policy is not None:  # un-learn a wrong completes_goal
                self._store.unmark_completes_goal(self._expected_policy)
            self._expecting = False
        # this visit serves the steps as given; the stored recipe is collapsed
        self._recipe = Recipe(
            policy_id,
            screen_id,
            steps,
            False,
            "ai",
            scope,
            claims_goal=claims,
            instance=tuple(nodes),
            shadow=existing.id if existing is not None and policy_id is None else None,
            serve_only=scope == "goal" and policy_id is None,
        )
        self._pin_instance(self._recipe, ctx)
        self._last_recipe = (policy_id, screen_id)
        return fresh

    def _stored_steps(self, steps: list[RecipeStep]) -> list[RecipeStep]:
        """A recipe as stored: swipes collapsed then capped (at most 3 in a row,
        task 21), AI-written labels redacted."""
        kept = serve.cap_swipes(serve.collapse_swipes(steps))
        masking = self._masking()
        return [serve.redact_step(s, masking) for s in kept]

    def _repair(self, ctx: ObsContext) -> Action:
        """No selector of the current step resolves: re-identify with the AI."""
        recipe = self._recipe
        assert recipe is not None
        hint = "selector not found"
        out = self._consult(ctx, hint, Resume("repair", ctx.ident, hint, recipe))
        if isinstance(out, Action):
            self._recipe = None
            return out
        resp, steps, fresh = out
        screen = self._known_screen(ctx, resp)
        dismissal = is_dismissal(resp, steps, ctx)
        # the same popup with another message or language: one more way to close it
        closes = (
            recipe.scope == "global"
            and dismissal
            and serve.merge_offset(recipe.steps, steps, fresh, 0) is not None
            and serve.new_question(recipe.steps, steps)
        )
        if not closes and (
            recipe.scope == "global" or (resp.is_obstacle and not dismissal)
        ):
            # task 19: repairing a global recipe (e.g. the dialog is gone but the
            # screen still matches its fingerprint) serves ANY answer once and
            # never stores it: a goal action would be replayed for every goal.
            # A dismissal with the same steps is merged instead (`closes`).
            # The failing obstacle loses its proven status; a later first visit
            # learns a fresh dismissal. Likewise an obstacle claim Atlas does
            # not accept as global never rewrites the goal recipe being repaired.
            fresh = self._start_ai_recipe(
                ctx, screen.id, resp, steps, fresh, serve_only=True
            )
            return self._serve(ctx, fresh)
        obstacle = resp.is_obstacle  # accepted as a global dismissal here
        offset = (
            None
            if obstacle and not closes  # never merged into the goal policy
            else serve.merge_offset(recipe.steps, steps, fresh, recipe.pos)
        )
        if offset is None:  # replace (or, for an obstacle, add a global policy)
            # a serve-only recipe stays serve-only (R1: never overwrite the
            # first-visit recipe); an obstacle answer is a separate policy
            serve_only = recipe.serve_only and not obstacle
            fresh = self._start_ai_recipe(
                ctx, screen.id, resp, steps, fresh, serve_only=serve_only
            )
            return self._serve(ctx, fresh)
        recipe.steps = serve.merge_selectors(recipe.steps, steps, offset)
        self._update_ai_recipe(ctx, recipe, resp)
        if recipe.completes_goal and not resp.goal_reached:
            # the page changed (a tour with one more step): the learned end is not
            # proven any more, it is learned again once the goal is seen reached
            recipe.completes_goal = False
            if recipe.policy_id is not None:
                self._store.unmark_completes_goal(recipe.policy_id)
        if recipe.policy_id is not None:  # the AI re-decided
            self._failed_pairs.discard((recipe.policy_id, screen.id))
        return self._serve(ctx, {offset + i: f for i, f in fresh.items()})

    def _update_ai_recipe(
        self, ctx: ObsContext, recipe: Recipe, resp: NavigatorResponse
    ) -> None:
        """Store a repaired/extended goal recipe. Its instance becomes the union of
        the recipe's, the answer's and the automatic detection's (never losing a
        protection); if that instance is not shown, the rest of the recipe is
        served only (not stored, the stored policy marked served with it).
        """
        recipe.check_instance = False  # the AI just decided on this very screen
        goal = recipe.scope == "goal"  # a global obstacle never has templates
        if not goal and not serve.dismissal_only(recipe.steps):
            recipe.policy_id = None  # never store a goal action as an obstacle
            return
        nodes = (
            self._goal_instance(ctx, recipe.instance, resp, recipe.steps)
            if goal
            else []
        )
        recipe.instance = tuple(nodes)
        self._pin_instance(recipe, ctx)
        if recipe.serve_only or recipe.policy_id is None:  # already serve-only
            recipe.serve_only = goal
            return
        if not self._instance_ok(nodes, ctx):
            recipe.shadow, recipe.policy_id = recipe.policy_id, None
            recipe.serve_only = True
            return
        self._touched.add(recipe.policy_id)
        self._store.update_policy_recipe(
            recipe.policy_id,
            self._stored_steps(recipe.steps),
            instance_nodes=nodes if goal else None,
        )

    def _extend(self, ctx: ObsContext, recipe: Recipe) -> Action:
        """The recipe ended on its own screen: ask what's next and append it."""
        hint = REWORDED_HINT if self._reworded else EXTEND_HINT
        resume = Resume("extend", ctx.ident, hint, recipe)
        out = self._consult(ctx, hint, resume)
        if isinstance(out, Action):
            return out
        resp, steps, fresh = out
        screen = self._known_screen(ctx, resp)
        if is_dismissal(resp, steps, ctx):
            fresh = self._start_ai_recipe(ctx, screen.id, resp, steps, fresh)
            return self._serve(ctx, fresh)
        offset = len(recipe.steps)
        recipe.steps = [*recipe.steps, *steps]
        recipe.pos, recipe.source = offset, "ai"
        self._update_ai_recipe(ctx, recipe, resp)
        if resp.goal_reached:  # verified on the next screen, then learned
            recipe.claims_goal = True
        self._recipe = recipe
        return self._serve(ctx, {offset + i: f for i, f in fresh.items()})

    def _request(
        self,
        ctx: ObsContext,
        hint: str | None,
        apps: tuple[list[str] | None, int],
        answer: dict[str, Any] | None,
    ) -> NavigatorRequest:
        return NavigatorRequest(
            goal=self.goal,
            variables=serve.variable_infos(self._variables),
            elements=serve.elements(ctx.root, self._masking()),
            screenshot=ctx.obs.screenshot,
            history=self._history[-HISTORY_SIZE:],
            previous_screen=self._previous_name,
            hint=hint,
            installed_apps=apps[0],
            installed_apps_omitted=apps[1],
            query_result=answer,
            entity_vars=list(self._entity_vars),
            resolvables=[
                spec
                for name, spec in self._resolvables.items()
                if name not in self._variables
            ],
            generatable=list(self._generate_specs.values()),
        )
