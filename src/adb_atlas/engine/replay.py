"""Which stored policy a run may replay blindly (spec §5.4), and starting a replay.

Replayed only if proven (more successes than recent failures) or created/updated
in this run, not failed on this screen in this run, and, for a goal policy, not
already fully served on this screen in this run (a cycle back to a screen must
never redo its recipe — e.g. re-send a message). Global obstacles stay replayable
(closing a popup twice is harmless) unless they need a variable this run lacks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from adb_atlas.contract import Action, VariableValue
from adb_atlas.engine import serve
from adb_atlas.engine.state import ObsContext, Recipe
from adb_atlas.knowledge.store import PolicyRecord


class Replays:
    """Mixin of `Run`: the replay side of a run."""

    _variables: dict[str, VariableValue]
    _recipe: Recipe | None
    _last_recipe: tuple[int, int] | None
    _failed_pairs: set[tuple[int, int]]
    # (goal policy, screen) whose recipe was fully served in this run
    _served_pairs: set[tuple[int, int]]
    _touched: set[int]  # policies created or updated in this run

    if TYPE_CHECKING:

        def _missing_package(self, steps: Any) -> str | None: ...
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
        """Called once a step is served: the last one makes the pair served."""
        if recipe.scope == "goal" and recipe.pos >= len(recipe.steps):
            self._served_pairs.add((recipe.policy_id, recipe.screen_id))

    def _replayable(self, policy: PolicyRecord | None, ctx: ObsContext) -> bool:
        if policy is None or not policy.recipe:
            return False
        if (policy.id, ctx.screen_id) in self._failed_pairs or self._served_here(
            policy, ctx
        ):
            return False
        if not (serve.proven(policy) or policy.id in self._touched):
            return False
        if policy.scope == "global" and not (
            serve.recipe_variables(policy.recipe) <= self._variables.keys()
        ):
            return False  # no need_variable for an obstacle: the AI handles it
        # launching an app this phone does not have: back to the AI (no penalty)
        return self._missing_package(policy.recipe) is None

    def _replay(self, ctx: ObsContext, policy: PolicyRecord) -> Action:
        assert ctx.screen is not None
        goal = policy.scope == "goal"
        self._recipe = Recipe(
            policy.id,
            ctx.screen.id,
            policy.recipe,
            policy.completes_goal and goal,
            "atlas",
            policy.scope,
            terminal=policy.terminal_screen_id,
        )
        self._last_recipe = (policy.id, ctx.screen.id)
        return self._serve(ctx)
