"""AI side of a run: consult the navigator, store what it teaches, repair recipes."""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from adb_atlas.ai.schema import (
    Navigator,
    NavigatorError,
    NavigatorRequest,
    NavigatorResponse,
)
from adb_atlas.contract import Action, VariableValue
from adb_atlas.engine import ai_log, serve
from adb_atlas.engine.instance import (
    clean,
    instance_error,
    instance_shown,
    invalid_templates,
)
from adb_atlas.engine.state import Ledger, ObsContext, Recipe, Resume
from adb_atlas.knowledge.store import AtlasStore, ScreenRecord
from adb_atlas.recipe import RecipeStep

if TYPE_CHECKING:
    from adb_atlas.atlas import AtlasConfig

HISTORY_SIZE = 10
EXTEND_HINT = "recipe finished, screen unchanged — what next?"
QUERY_LIMIT_HINT = "query limit reached / already answered — see history, act now"
GOAL_CHECK_HINT = "the steps meant to reach the goal were executed — is it reached?"
ALREADY_SERVED_HINT = (
    "this screen's recipe was already executed in this run (see history)"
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
    _expected_instance: tuple[str, ...]
    _failed_pairs: set[tuple[int, int]]
    _touched: set[int]
    _steps: int
    id: str
    _ai_lines: list[str]

    if TYPE_CHECKING:  # provided by the Queries mixin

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
                name=resp.screen_name,
                description=resp.screen_description,
                is_obstacle=resp.is_obstacle,
                thumbnail=serve.thumbnail(ctx.obs.screenshot),
                elements=serve.elements(ctx.root, self._variables),
                locale=ctx.obs.locale,
                app_version=ctx.obs.app_version,
            )
        self._record_transition(ctx.screen.id)
        return ctx.screen

    def _consult(self, ctx: ObsContext, hint: str | None, resume: Resume) -> Consulted:
        """Ask the AI; terminal answers and queries come back as an Action, recipes
        as steps. `resume`: how to ask again after a query. Every decide is logged."""
        apps = self._apps_for_ai()
        answer = self._take_query_result()  # used once
        failure = ""
        base = hint  # a refused query adds to it, never replaces it
        for _ in range(2):
            req = self._request(ctx, hint, apps, answer)
            step_idx, started = self._steps, time.monotonic()
            try:
                resp = self._nav.decide(req)
            except NavigatorError as exc:
                self._log_ai_call(req, None, "error", str(exc), step_idx, started)
                return self._terminal("failed", "atlas", str(exc), ctx)
            verdict = self._judge(ctx, resp, base, resume)
            if isinstance(verdict, _Retry):
                self._log_ai_call(
                    req, resp, "invalid", verdict.failure, step_idx, started
                )
                hint, failure = verdict.hint, verdict.failure
                continue
            self._log_ai_call(req, resp, "ok", None, step_idx, started)
            return verdict
        return self._terminal("failed", "atlas", failure, ctx)

    def _judge(
        self, ctx: ObsContext, resp: NavigatorResponse, base: str | None, resume: Resume
    ) -> Consulted | _Retry:
        """Act on one AI answer, or say why it must be asked again."""
        bad = invalid_templates(resp.screen_instance, set(self._variables))
        if bad:  # screen_instance must name the run's variables only
            error = instance_error(bad)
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
        converted = serve.convert_response(resp, ctx, self._variables)
        if isinstance(converted, str):
            return _Retry(converted, f"invalid AI response: {converted}")
        return resp, *converted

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
            redact=serve.secret_redactor(self._variables),
        )
        self._store.add_ai_call(self.id, **row)
        self._ai_lines.append(ai_log.summary_line(row))

    def _verify_goal(self, ctx: ObsContext, hint: str | None, looping: bool) -> Action:
        """A goal-completing recipe ended: Atlas, not the caller, decides done.

        A policy has ONE terminal screen, matched by screen id only (local state
        ignored): known limitation. Terminal screen → done without AI, if the
        policy is instance-specific only when its instance is shown. Elsewhere a
        global obstacle policy may replay (closing a popup is harmless), but never
        a goal policy, which could repeat the action (re-send): the AI checks.
        """
        terminal = self._expected_terminal
        if (
            terminal is not None
            and ctx.screen_id == terminal
            and self._instance_verified(ctx, self._expected_instance)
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
        return self._ask(ctx, resume.hint)

    def _ask(self, ctx: ObsContext, hint: str | None) -> Action:
        out = self._consult(ctx, hint, Resume("ask", ctx.ident, hint))
        if isinstance(out, Action):
            return out
        resp, steps, nodes = out
        screen = self._known_screen(ctx, resp)
        self._start_ai_recipe(ctx, screen.id, resp, steps)
        return self._serve(ctx, nodes)

    def _instance_verified(self, ctx: ObsContext, templates: Iterable[str]) -> bool:
        return instance_shown(templates, self._variables, ctx.root)

    def _start_ai_recipe(
        self,
        ctx: ObsContext,
        screen_id: int,
        resp: NavigatorResponse,
        steps: list[RecipeStep],
    ) -> None:
        """Store the AI's recipe as the screen's policy and start serving it.

        Persist rule for instance-specific screens (task 15): a goal answer is
        stored only if the instance of the existing goal policy AND of the answer
        (`screen_instance`) are shown. Otherwise (e.g. the app reopened another
        contact's conversation and the AI answers "back") it is served for this
        visit only, never stored over the policy.
        """
        scope = "global" if resp.is_obstacle else "goal"
        # completes_goal is learned only once the resulting screen proves it
        claims = resp.goal_reached and scope == "goal"  # obstacles never complete
        templates = clean(resp.screen_instance) if scope == "goal" else []
        existing = (
            self._store.get_policy(self.goal, screen_id, scope="goal")
            if scope == "goal"
            else None
        )
        known = list(existing.instance_templates) if existing is not None else []
        policy_id: int | None = None
        if self._instance_verified(ctx, [*known, *templates]):
            policy = self._store.save_policy(
                goal=None if resp.is_obstacle else self.goal,
                screen_id=screen_id,
                recipe=serve.collapse_swipes(steps),
                scope=scope,
                instance_templates=templates,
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
            instance=tuple(templates),
        )
        self._last_recipe = (policy_id, screen_id)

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
        offset = (
            None
            if resp.is_obstacle  # an obstacle never merges into the goal policy
            else serve.merge_offset(recipe.steps, steps, fresh, recipe.pos)
        )
        if offset is None:  # replace (or, for an obstacle, add a global policy)
            self._start_ai_recipe(ctx, screen.id, resp, steps)
            return self._serve(ctx, fresh)
        recipe.steps = serve.merge_selectors(recipe.steps, steps, offset)
        self._update_ai_recipe(ctx, recipe, resp)
        if recipe.policy_id is not None:  # the AI re-decided
            self._failed_pairs.discard((recipe.policy_id, screen.id))
        return self._serve(ctx, {offset + i: f for i, f in fresh.items()})

    def _update_ai_recipe(
        self, ctx: ObsContext, recipe: Recipe, resp: NavigatorResponse
    ) -> None:
        """Store a repaired/extended goal recipe. Its instance templates become the
        union of the policy's and the answer's (never losing a protection); if that
        instance is not shown, the rest of the recipe is served only (not stored).
        """
        recipe.check_instance = False  # the AI just decided on this very screen
        goal = recipe.scope == "goal"  # a global obstacle never has templates
        templates = clean([*recipe.instance, *resp.screen_instance]) if goal else []
        recipe.instance = tuple(templates)
        if recipe.policy_id is None:  # already serve-only
            return
        if not self._instance_verified(ctx, templates):
            recipe.policy_id = None
            return
        self._touched.add(recipe.policy_id)
        self._store.update_policy_recipe(
            recipe.policy_id,
            serve.collapse_swipes(recipe.steps),
            instance_templates=templates if goal else None,
        )

    def _extend(self, ctx: ObsContext, recipe: Recipe) -> Action:
        """The recipe ended on its own screen: ask what's next and append it."""
        resume = Resume("extend", ctx.ident, EXTEND_HINT, recipe)
        out = self._consult(ctx, EXTEND_HINT, resume)
        if isinstance(out, Action):
            return out
        resp, steps, fresh = out
        screen = self._known_screen(ctx, resp)
        if resp.is_obstacle:
            self._start_ai_recipe(ctx, screen.id, resp, steps)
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
            elements=serve.elements(ctx.root, self._variables),
            screenshot=ctx.obs.screenshot,
            history=self._history[-HISTORY_SIZE:],
            previous_screen=self._previous_name,
            hint=hint,
            installed_apps=apps[0],
            installed_apps_omitted=apps[1],
            query_result=answer,
        )
