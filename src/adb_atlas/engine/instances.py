"""Instance protection inside a run (tasks 15/16): which nodes prove the instance a
goal policy is specific to, and whether they are shown.

The instance of a goal policy is the union, never shrinking, of:
- the templates and nodes already stored on the screen's goal policy;
- the AI's `screen_instance` (its element, when non-editable, becomes the node);
- the automatic detection (adb_atlas.instance.detect_instance_nodes) on the
  goal's variables and the caller's `entity_vars`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from adb_atlas.ai.schema import NavigatorResponse
from adb_atlas.contract import VariableValue
from adb_atlas.engine.state import ObsContext, Recipe
from adb_atlas.instance import (
    TEMPLATE,
    InstanceNode,
    NodeLike,
    as_node,
    candidate_nodes,
    detect_instance_nodes,
    in_scrollable,
    instance_shown,
    instance_snapshot,
    merge_nodes,
    mismatch_hint,
    node_shows,
    resolve_instance_node,
    value_of,
)
from adb_atlas.knowledge.store import PolicyRecord
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.parse import SYSTEMUI_PACKAGE, UiNode
from adb_atlas.screen.selector import build_selector


class Instances:
    """Mixin of `Run`: instance nodes and their check."""

    goal: str
    _variables: dict[str, VariableValue]
    _entity_vars: tuple[str, ...]

    def _instance_ok(self, nodes: Iterable[NodeLike], ctx: ObsContext) -> bool:
        return instance_shown(nodes, self._variables, ctx.root)

    def _pin_instance(self, recipe: Recipe, ctx: ObsContext) -> None:
        """Remember how the instance looked when the recipe started here."""
        recipe.instance_verified = self._instance_ok(recipe.instance, ctx)
        recipe.instance_snapshot = instance_snapshot(recipe.instance, ctx.root)

    def _instance_kept(self, recipe: Recipe, ctx: ObsContext) -> bool:
        """Before each later step of a goal recipe (learned or replayed, and on
        resume after an obstacle): a verified instance must still be shown; an
        instance that could not be verified when the AI decided (e.g. the header
        shows a name, the variable is a number) must show the very same texts."""
        if recipe.scope != "goal" or not recipe.instance:
            return True
        if recipe.instance_verified:
            return self._instance_ok(recipe.instance, ctx)
        # an instance node that resolves to nothing (now or when pinned) never
        # proves the same instance: the AI is asked
        before = recipe.instance_snapshot
        return (
            before is not None
            and instance_snapshot(recipe.instance, ctx.root) == before
        )

    def _instance_mismatch(
        self, policy: PolicyRecord | None, ctx: ObsContext
    ) -> str | None:
        """Hint for the AI when a goal policy's instance is not shown, else None."""
        if policy is None or policy.scope != "goal" or not policy.instance_nodes:
            return None
        if self._instance_ok(policy.instance_nodes, ctx):
            return None
        return mismatch_hint(policy.instance_nodes)

    def _detection_names(self) -> Sequence[str]:
        """Variables whose value may identify the instance: the goal's own
        placeholders and the caller's entity variables."""
        return [*TEMPLATE.findall(self.goal), *self._entity_vars]

    def _answer_nodes(
        self, resp: NavigatorResponse, ctx: ObsContext
    ) -> list[InstanceNode]:
        """The AI's refs; an element that is missing, editable (typed text) or in
        the system UI is dropped (the template stays, whole-screen rule). An
        element inside a scrollable container (a history bubble) is replaced by
        the one non-scrollable candidate showing the value, else dropped."""
        out: list[InstanceNode] = []
        for ref in resp.screen_instance:
            node = (
                ctx.node(ref.element_index) if ref.element_index is not None else None
            )
            if node is not None and in_scrollable(node):
                node = self._unique_candidate(ref.template, ctx)
            if node is None or node.editable or node.package == SYSTEMUI_PACKAGE:
                out.append(InstanceNode(template=ref.template.strip()))
                continue
            selector = build_selector(node, self._variables, ctx.obs.locale)
            out.append(InstanceNode.from_node(ref.template, selector))
        return out

    def _unique_candidate(self, template: str, ctx: ObsContext) -> UiNode | None:
        m = TEMPLATE.fullmatch(template.strip())
        value = value_of(m.group(1), self._variables) if m else None
        if value is None:
            return None
        shown = [n for n in candidate_nodes(ctx.root) if node_shows(n, value)]
        return shown[0] if len(shown) == 1 else None

    def _usable_known(
        self,
        known: Iterable[NodeLike],
        ctx: ObsContext,
    ) -> list[InstanceNode]:
        """Stored nodes, except a stale one that designates no node on this screen
        (an app update renamed it): its selector is dropped, so the AI's node
        replaces it, else the template stays without node (whole-screen rule)."""
        out: list[InstanceNode] = []
        for item in known:
            node = as_node(item)
            if (
                node.selector is not None
                and resolve_instance_node(node.selector, ctx.root) is None
            ):
                node = InstanceNode(template=node.template)
            out.append(node)
        return out

    def _auto_nodes(
        self, ctx: ObsContext, steps: Iterable[RecipeStep]
    ) -> list[InstanceNode]:
        """Automatic detection, minus the variables the recipe types or adjusts
        on this screen: a typed value echoes back (search results, recipient
        chips), an adjusted one ends up shown (task 22): neither proves anything
        about the screen."""
        typed = {
            name
            for step in steps
            for template in (
                step.text_template,
                step.adjust.target_template if step.adjust else None,
            )
            if template
            for name in TEMPLATE.findall(template)
        }
        names = [n for n in self._detection_names() if n not in typed]
        found = detect_instance_nodes(names, self._variables, ctx.root)
        return [
            InstanceNode.from_node(
                template, build_selector(node, self._variables, ctx.obs.locale)
            )
            for template, node in found
        ]

    def _goal_instance(
        self,
        ctx: ObsContext,
        known: Iterable[NodeLike],
        resp: NavigatorResponse,
        steps: Iterable[RecipeStep],
    ) -> list[InstanceNode]:
        """Union of the known nodes, the answer's and the automatic detection's.
        For one template the node comes from the first source that has one: the
        stored policy (it proved the instance once), else the AI's element, else
        the detection (which another node showing the value, e.g. the target's
        number in a banner of the wrong conversation, could fool). A template
        without element never drops a known node."""
        auto = self._auto_nodes(ctx, steps)
        answer = self._answer_nodes(resp, ctx)
        return merge_nodes(auto, answer, self._usable_known(known, ctx))
