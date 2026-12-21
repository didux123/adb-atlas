"""Which stored policy a run may replay blindly (spec §5.4), and starting a replay.

Replayed only if proven (more successes than recent failures) or created/updated
in this run, not failed on this screen in this run, and, for a goal policy, not
already served on this screen in this run (one executed step is enough: a cycle
back to a screen must never redo its recipe — e.g. re-send a message) and, when
the screen is specific to a variable instance (tasks 15/16, e.g. a conversation
with {contact}), only if that instance is shown. Global obstacles stay replayable (closing a popup twice is
harmless) unless they need a variable this run lacks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from adb_atlas.contract import Action, VariableValue
from adb_atlas.engine import serve
from adb_atlas.engine.state import ObsContext, Recipe
from adb_atlas.knowledge.store import PolicyRecord

# steps that only move between screens: they never do a goal's effect
NAVIGATION_TYPES = frozenset({"back", "home", "launch_app", "wait", "swipe", "query"})


class Replays:
    """Mixin of `Run`: the replay side of a run."""

    _variables: dict[str, VariableValue]
    _recipe: Recipe | None
    _last_recipe: tuple[int | None, int] | None
    _failed_pairs: set[tuple[int, int]]
    # (goal policy, screen) whose recipe was fully served in this run
    _served_pairs: dict[tuple[int, int], tuple[int, int]]
    _touched: set[int]  # policies created or updated in this run
    # a goal recipe interrupted by an obstacle, resumed when its screen returns
    _suspended: Recipe | None

    if TYPE_CHECKING:

        def _instance_mismatch(
            self, policy: PolicyRecord | None, ctx: ObsContext
        ) -> str | None: ...

        def _missing_package(self, steps: Any) -> str | None: ...
        def _pin_instance(self, recipe: Recipe, ctx: ObsContext) -> None: ...
        def _serve(
            self, ctx: ObsContext, fresh: serve.Fresh | None = None
        ) -> Action: ...

    def _served_here(self, policy: PolicyRecord | None, ctx: ObsContext) -> bool:
        """A goal policy whose recipe was already fully served on this screen."""
        return (
            policy is not None
            and policy.scope == "goal"
            and (policy.id, ctx.screen_id) in self._served_pairs
        )

    def _mark_served(self, recipe: Recipe) -> None:
        """Called once a step is served: a goal recipe is served on its screen as
        soon as one of its steps was (R2: never restarted at step 0 in this run).
        A serve-only recipe that went to its end and did more than navigate
        (back, home...) marks the stored policy it stands in for (task 16): its
        steps may have done that policy's effect (a send)."""
        if recipe.scope != "goal" or recipe.pos < 1:
            return
        count = (min(recipe.pos, len(recipe.steps)), len(recipe.steps))
        if recipe.policy_id is not None:
            self._served_pairs[(recipe.policy_id, recipe.screen_id)] = count
        if (
            recipe.shadow is not None
            and recipe.pos >= len(recipe.steps)
            and any(step.type not in NAVIGATION_TYPES for step in recipe.steps)
        ):
            self._served_pairs[(recipe.shadow, recipe.screen_id)] = count

    def _replayable(self, policy: PolicyRecord | None, ctx: ObsContext) -> bool:
        if policy is None or not policy.recipe:
            return False
        if (policy.id, ctx.screen_id) in self._failed_pairs or self._served_here(
            policy, ctx
        ):
            return False
        if not (serve.proven(policy) or policy.id in self._touched):
            return False
        if self._instance_mismatch(policy, ctx) is not None:
            return False
        if policy.scope == "global" and not serve.dismissal_only(policy.recipe):
            return False  # task 19: an obstacle recipe only dismisses
        if policy.scope == "global" and not (
            serve.recipe_variables(policy.recipe) <= self._variables.keys()
        ):
            return False  # no need_variable for an obstacle: the AI handles it
        # launching an app this phone does not have: back to the AI (no penalty)
        return self._missing_package(policy.recipe) is None

    def _replay(self, ctx: ObsContext, policy: PolicyRecord) -> Action:
        assert ctx.screen is not None
        goal = policy.scope == "goal"
        if goal:  # another goal recipe starts: an interrupted one is over
            self._suspended = None
        # task 21: a recipe stored before the swipe cap is served only up to its
        # 3rd consecutive swipe; then it counts as finished on this screen and
        # the AI is asked (extend/replace re-saves it capped)
        self._recipe = Recipe(
            policy.id,
            ctx.screen.id,
            serve.cap_swipes(list(policy.recipe)),
            policy.completes_goal and goal,
            "atlas",
            policy.scope,
            terminal=policy.terminal_screen_id,
            instance=policy.instance_nodes if goal else (),
            check_instance=goal and bool(policy.instance_nodes),
        )
        self._pin_instance(self._recipe, ctx)
        self._last_recipe = (policy.id, ctx.screen.id)
        return self._serve(ctx)
