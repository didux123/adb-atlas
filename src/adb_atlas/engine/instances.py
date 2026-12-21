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
from adb_atlas.engine.state import ObsContext
from adb_atlas.instance import (
    TEMPLATE,
    InstanceNode,
    NodeLike,
    detect_instance_nodes,
    instance_shown,
    merge_nodes,
    mismatch_hint,
)
from adb_atlas.knowledge.store import PolicyRecord
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.parse import SYSTEMUI_PACKAGE
from adb_atlas.screen.selector import build_selector


class Instances:
    """Mixin of `Run`: instance nodes and their check."""

    goal: str
    _variables: dict[str, VariableValue]
    _entity_vars: tuple[str, ...]

    def _instance_ok(self, nodes: Iterable[NodeLike], ctx: ObsContext) -> bool:
        return instance_shown(nodes, self._variables, ctx.root)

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
        the system UI is dropped (the template stays, whole-screen rule)."""
        out: list[InstanceNode] = []
        for ref in resp.screen_instance:
            node = (
                ctx.node(ref.element_index) if ref.element_index is not None else None
            )
            if node is None or node.editable or node.package == SYSTEMUI_PACKAGE:
                out.append(InstanceNode(template=ref.template.strip()))
                continue
            selector = build_selector(node, self._variables, ctx.obs.locale)
            out.append(InstanceNode.from_node(ref.template, selector))
        return out

    def _auto_nodes(
        self, ctx: ObsContext, steps: Iterable[RecipeStep]
    ) -> list[InstanceNode]:
        """Automatic detection, minus the variables the recipe types on this
        screen: a typed value echoes back (search results, recipient chips) and
        proves nothing about the screen."""
        typed = {
            name
            for step in steps
            if step.text_template
            for name in TEMPLATE.findall(step.text_template)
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
        return merge_nodes(auto, self._answer_nodes(resp, ctx), known)
