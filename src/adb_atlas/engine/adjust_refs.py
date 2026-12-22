"""AI `adjust` answers → recipe steps, and the node references they store (task 22):
validation of the designated elements and target, building and resolving NodeRefs."""

from __future__ import annotations

from collections.abc import Collection, Mapping

from adb_atlas.adjust import node_text, value_node
from adb_atlas.ai.schema import AiAction
from adb_atlas.contract import Secret, Selector, VariableValue, printable
from adb_atlas.engine.state import ObsContext
from adb_atlas.recipe import AdjustSpec, NodeRef, RecipeStep
from adb_atlas.screen.parse import UiNode, iter_nodes, shows_hint
from adb_atlas.screen.selector import build_selector, structural_path
from adb_atlas.templates import placeholders

MAX_DISPLAY_LEN = 100
NOTHING_SHOWN = (
    "adjust: the element of value_index shows no text: designate the element that "
    "displays the value (possibly a separate label, or a text field still showing a "
    "placeholder)"
)


def node_ref(
    node: UiNode,
    root: UiNode,
    variables: Mapping[str, VariableValue],
    locale: str | None,
) -> NodeRef:
    """An adjust node: its selector without text/description (a wheel's text is
    its value) and its rank among the nodes that selector matches here."""
    selector = build_selector(node, variables, locale).model_copy(
        update={"text": None, "content_desc": None, "row_text": None, "within": None}
    )
    matches = ref_matches(selector, root)
    rank = next((i for i, n in enumerate(matches) if n is node), 0)
    return NodeRef(selector=selector, rank=rank)


def ref_matches(selector: Selector, root: UiNode) -> list[UiNode]:
    """Nodes with the selector's resource id, structural path and class."""
    return [
        n
        for n in iter_nodes(root)
        if (not selector.resource_id or n.resource_id == selector.resource_id)
        and (
            not selector.structural_path
            or structural_path(n) == selector.structural_path
        )
        and (not selector.class_name or n.class_name == selector.class_name)
    ]


def resolve_ref(ref: NodeRef | None, root: UiNode) -> UiNode | None:
    if ref is None:
        return None
    matches = ref_matches(ref.selector, root)
    return matches[ref.rank] if ref.rank < len(matches) else None


def adjust_error(
    action: AiAction,
    variables: Mapping[str, VariableValue],
    secrets: Collection[str] = (),
) -> str | None:
    """Why an AI adjust target is refused: it must reference variables only, none
    of them a Secret (its value could not be read or compared without exposing
    it), nor one of `secrets` (names Atlas would create as Secret). A name without
    a value yet is valid: created, or asked to the caller, when it is served."""
    names = placeholders(action.target_template or "")
    if not names:
        return (
            "adjust: target_template must reference a variable by its {name}, never "
            "a literal value; if no listed variable holds it, use need_variable"
        )
    if any(
        name in secrets or isinstance(variables.get(name), Secret) for name in names
    ):
        return "adjust: target_template must not reference a secret variable"
    if action.display is not None and (
        not printable(action.display).strip() or len(action.display) > MAX_DISPLAY_LEN
    ):
        return f"adjust: display must be 1-{MAX_DISPLAY_LEN} printable characters"
    return None


def shows_something(value: UiNode | None, control: UiNode | None) -> bool:
    """The value node has a text to read, or is a text field (maybe still empty
    or showing its placeholder)."""
    shown = value_node(value, control)
    return shown is not None and (shown.editable or bool(node_text(shown)))


def shown_text(node: UiNode | None) -> str:
    """The value a node shows; "" when there is none, or only a field's hint."""
    if node is None or shows_hint(node):
        return ""
    return printable(node_text(node)).strip()


def adjust_step(
    action: AiAction,
    ctx: ObsContext,
    variables: Mapping[str, VariableValue],
    secrets: Collection[str] = (),
) -> RecipeStep | str:
    """An AI adjust action → its recipe step, or an error hint."""
    error = adjust_error(action, variables, secrets)
    if error is not None:
        return error
    refs: dict[str, NodeRef | None] = {}
    nodes: dict[str, UiNode] = {}
    for role, index in (
        ("value", action.value_index),
        ("control", action.control_index),
        ("inc", action.inc_index),
        ("dec", action.dec_index),
    ):
        if index is None:
            refs[role] = None
            continue
        node = ctx.node(index)
        if node is None:
            return "invalid element index"
        if role == "value" and node.password:
            return "adjust: value_index must not be a password field"
        nodes[role] = node
        refs[role] = node_ref(node, ctx.root, variables, ctx.obs.locale)
    if not shows_something(nodes.get("value"), nodes.get("control")):
        return NOTHING_SHOWN
    value = refs["value"]
    assert value is not None  # AiAction requires value_index
    buttons = refs["inc"] is not None and refs["dec"] is not None
    spec = AdjustSpec(
        target_template=(action.target_template or "").strip(),
        part=action.part or "whole",
        orientation=action.orientation or "vertical",
        value=value,
        control=None if buttons else refs["control"],
        inc=refs["inc"] if buttons else None,
        dec=refs["dec"] if buttons else None,
        display=printable(action.display).strip() if action.display else None,
        display_saw=shown_text(value_node(nodes["value"], nodes.get("control"))),
    )
    return RecipeStep(type="adjust", adjust=spec)
