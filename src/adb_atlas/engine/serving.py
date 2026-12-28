"""Serving recipe steps as Actions, recording them, ending a run (mixin of Run)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from adb_atlas.contract import (
    Action,
    GenerateSpec,
    MissingVariable,
    ResolvableSpec,
    RunStatus,
    Target,
    VariableValue,
    merge_resolvable,
)
from adb_atlas.engine import serve
from adb_atlas.engine.discover import HISTORY_SIZE
from adb_atlas.engine.needs import as_secret_need
from adb_atlas.engine.state import Ledger, ObsContext, Pending, Recipe, Source
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.parse import UiNode

if TYPE_CHECKING:
    from adb_atlas.atlas import AtlasConfig


class Serving:
    """Mixin of `Run`: the current recipe step → an Action (recorded, pending)."""

    id: str
    goal: str
    status: RunStatus
    _config: AtlasConfig
    _store: AtlasStore
    _variables: dict[str, VariableValue]
    _recipe: Recipe | None
    _pending: Pending | None
    _last_row: int | None
    _last_action: Action | None
    _last_recipe: tuple[int | None, int] | None
    _history: list[str]
    _steps: int
    _failed_now: set[int]
    _ledger: Ledger
    _content_moved: bool
    _resolvables: dict[str, ResolvableSpec]
    _generate_specs: dict[str, GenerateSpec]
    _needs: dict[str, tuple[MissingVariable, str | None]]
    _need_resume: str | None
    _kept_screen: int | None

    if TYPE_CHECKING:

        def _repair(self, ctx: ObsContext) -> Action: ...
        def _serve_adjust(
            self,
            ctx: ObsContext,
            recipe: Recipe,
            step: RecipeStep,
            source: Source,
            fresh: serve.Fresh | None,
        ) -> Action: ...
        def _forget_kept(self) -> None: ...
        def _mark_served(self, recipe: Recipe) -> None: ...
        def _ensure_generated(self, ctx: ObsContext, names: set[str]) -> None: ...
        def _note_typed(self, ctx: ObsContext, template: str | None) -> None: ...
        def _redact(self, text: str) -> str: ...
        def _masking(self) -> dict[str, VariableValue]: ...
        def _generatable_need(
            self, ctx: ObsContext, missing: MissingVariable | None
        ) -> Action | None: ...

    # ---- serving ---------------------------------------------------------------------

    def _serve(self, ctx: ObsContext, fresh: serve.Fresh | None = None) -> Action:
        """Serve the current recipe step. `fresh`: nodes the AI just designated."""
        recipe = self._recipe
        assert recipe is not None and ctx.screen is not None
        pos = recipe.pos
        step = recipe.steps[pos]
        # task 21: a variable Atlas may create is created, never asked for
        if step.type == "need_variable":
            again = self._generatable_need(ctx, step.missing)
            if again is not None:  # created/replaced: the AI decided again
                return again
        else:
            self._ensure_generated(ctx, serve.recipe_variables([step]))
        source: Source = "ai" if fresh is not None else recipe.source
        if step.type == "adjust":  # task 22: served as swipes/taps, no AI
            return self._serve_adjust(ctx, recipe, step, source, fresh)
        target: Target | None = None
        node: UiNode | None = None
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
            node = found[1]
            target = serve.node_target(node, found[0], ctx.obs.screen_size)
        elif step.rel_point is not None:
            target = Target(rel_point=step.rel_point)
        action = self._emit_step(ctx, recipe, pos, step, target, source, node)
        if action.type != "need_variable":
            recipe.pos += 1
            self._mark_served(recipe)
        return action

    def _missing(self, step: RecipeStep, name: str) -> MissingVariable:
        """What to ask for a variable a replayed step lacks: the need stored with
        the step (the same name/kind/secret as when learned), else the caller's
        resolvable of that name, else a plain text input."""
        spec = self._resolvables.get(name)
        if step.need is not None and step.need.name == name:
            return merge_resolvable(step.need, spec)
        if spec is not None:
            return MissingVariable(
                name=name,
                description=spec.description or "required by the recipe",
                kind=spec.kind,
            )
        if step.type == "push_file":
            return MissingVariable(
                name=name, description="file required by the recipe", kind="file"
            )
        # another name in the same field: as secret as the one stored
        kind = "password" if step.need is not None and step.need.secret else "text"
        return MissingVariable(
            name=name, description="required by the recipe", kind=kind
        )

    def _ask_missing(
        self, ctx: ObsContext, step: RecipeStep, name: str, source: Source
    ) -> Action:
        """need_variable for a variable the current step lacks; the recipe is kept
        at this step: provide() resumes it without the AI (task 17)."""
        assert ctx.screen is not None
        self._need_resume = name
        return self._emit(
            Action(
                type="need_variable",
                missing=self._missing(step, name),
                source=source,
                screen_id=ctx.screen.id,
                reason=f"unknown variable {name}",
            ),
            ctx,
        )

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
        node: UiNode | None = None,
    ) -> Action:
        """Turn a recipe step into an Action, record it and make it pending."""
        assert ctx.screen is not None
        reason = f"{ctx.screen.name} — step {pos + 1}/{len(recipe.steps)}"
        file_var = step.file_var if step.type == "push_file" else None
        if file_var and file_var not in self._variables:
            return self._ask_missing(ctx, step, file_var, source)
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
            return self._ask_missing(ctx, step, exc.args[0], source)
        if step.type == "type_text" and (node is None or not node.password):
            action.secret_in_plain_field = serve.references_secret(
                step.text_template, self._variables
            )
        self._emit(action, ctx, policy_id=recipe.policy_id, pos=pos, step=step)
        if (
            recipe.scope == "goal"
            and step.type != "need_variable"
            and ctx.screen.id != self._kept_screen
        ):
            self._forget_kept()  # the goal goes on elsewhere (task 22)
        if step.type == "type_text":
            self._note_typed(ctx, step.text_template)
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
            ctx.texts,
            touched=ctx.touched(node)
            if node is not None and step.type in ("tap", "long_press")
            else None,
        )
        line = serve.history_line(ctx.screen.name, step, node)
        self._history.append(self._redact(line))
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
        if action.type == "need_variable" and action.missing is not None:
            # the caller's declared secrecy/kind wins over the AI's (task 17)
            spec = self._resolvables.get(action.missing.name)
            action.missing = as_secret_need(
                merge_resolvable(action.missing, spec),
                self._generate_specs.get(action.missing.name),
            )
            ident = ctx.ident if ctx is not None else None
            self._needs[action.missing.name] = (action.missing, ident)
        self._last_row = self._store.add_run_step(
            self.id,
            screen_id=ctx.screen_id if ctx else None,
            policy_id=policy_id,
            recipe_pos=pos,
            action=serve.masked_action(action, step, self._masking()),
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

    def _close(
        self, status: Literal["done", "aborted", "failed"], *, learn: bool = True
    ) -> None:
        """End the run; done/aborted confirm the executed policies, failed nothing
        (nor aborted with `learn` False)."""
        self.status = status
        self._recipe = None
        if status == "done" or (status == "aborted" and learn):
            self._store.confirm_policies(self._ledger.policy_ids())
        last_goal = self._ledger.last_goal_policy()
        if status == "done" and last_goal is not None:
            self._store.mark_completes_goal(last_goal)
        self._store.set_run_status(self.id, status)

    def _fail_policy(self, policy_id: int | None) -> None:
        """Count a failure; too many in a row deactivate the policy. None (a
        serve-only recipe): nothing stored, nothing to count."""
        if policy_id is None:
            return
        self._failed_now.add(policy_id)
        self._store.record_policy_failure(
            policy_id, self._config.max_consecutive_failures
        )
