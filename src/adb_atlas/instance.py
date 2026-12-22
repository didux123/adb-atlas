"""Instance-specific screens (tasks 15/16): is the instance a screen is specific to
shown? Pure helpers, shared by the AI layer and the engine (app-agnostic).

A screen such as a conversation has the same fingerprint whatever the contact.
Its goal policy records, per template (``{contact}``), the *instance node*: the
non-editable node that shows the instance (the conversation header), stored as a
selector WITHOUT text (the value never reaches the atlas). Before a replay the
rendered value is compared with that node only, and the node's whole text must
BE the value (same tokens: "Paul" is not shown by "Paul, Marie et Jean"); without
a known node, with the non-editable nodes outside scrollable containers (never
the message history), where the value's tokens must be a contiguous run of a
node's tokens ("Al" never matches "Salut", "Paul" never "Paulette").

Tokens: NFKD, diacritics dropped, casefold, punctuation = separator. A digit-only
value (a phone number, an id) is compared on digits: a run of digit tokens that
is bounded on both sides (no digit token before or after it); same length → full equality,
different lengths (a country prefix) → the trailing 9 digits when both have
>= 9 ("+33 6 12 34 56 78" matches "06 12 34 56 78", "1123456789" never
"2123456789"). Values with fewer than 3 letters/digits (or fewer than 6 digits
for a digit-only value) cannot be verified: never shown, the AI is
asked. A Secret is never shown, a File is checked by its file name.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from adb_atlas.contract import File, Secret, Selector, VariableValue
from adb_atlas.screen.parse import SYSTEMUI_PACKAGE, UiNode, iter_nodes
from adb_atlas.screen.selector import structural_path

TEMPLATE = re.compile(r"\{(\w+)\}")
TRAILING_DIGITS = 9
MIN_LETTERS = 3  # non digit-only values
MIN_DIGITS = 6  # digit-only values
_SEPARATOR = re.compile(r"[^0-9a-z]+")


class InstanceNode(BaseModel):
    """One instance template of a goal policy and the node that shows it.

    `selector` None: no node known, the whole-screen fallback rule applies.
    The selector never carries text: only ids, structural path and class.
    """

    model_config = ConfigDict(frozen=True)

    template: str
    selector: Selector | None = None

    @classmethod
    def from_node(cls, template: str, selector: Selector | None) -> InstanceNode:
        """Strip the selector's text: the instance's value is never stored."""
        if selector is not None:
            selector = selector.model_copy(
                update={
                    "text": None,
                    "content_desc": None,
                    "row_text": None,
                    "within": None,
                }
            )
        return cls(template=template.strip(), selector=selector)


NodeLike = InstanceNode | str


def as_node(item: NodeLike) -> InstanceNode:
    return item if isinstance(item, InstanceNode) else InstanceNode(template=item)


def templates_of(nodes: Iterable[NodeLike]) -> list[str]:
    return list(dict.fromkeys(as_node(n).template.strip() for n in nodes))


def merge_nodes(*groups: Iterable[NodeLike]) -> list[InstanceNode]:
    """Union by template (first-seen order). A later group's selector replaces an
    earlier one; a template without selector never drops a known selector."""
    merged: dict[str, InstanceNode] = {}
    for group in groups:
        for item in group:
            node = as_node(item)
            key = node.template.strip()
            old = merged.get(key)
            if old is None or node.selector is not None:
                merged[key] = InstanceNode(template=key, selector=node.selector)
    return list(merged.values())


# ---- validation -------------------------------------------------------------------


def invalid_templates(templates: Iterable[str], names: set[str]) -> list[str]:
    """Entries that are not exactly one `{name}` of a known variable."""
    bad: list[str] = []
    for entry in templates:
        m = TEMPLATE.fullmatch(entry.strip())
        if m is None or m.group(1) not in names:
            bad.append(entry)
    return bad


def unknown_names(bad: Iterable[str]) -> list[str]:
    """The names of invalid entries when all are well-formed `{name}` templates
    (variables nobody gave), else []."""
    found = [TEMPLATE.fullmatch(entry.strip()) for entry in bad]
    return [m.group(1) for m in found if m] if all(found) else []


def instance_error(bad: list[str]) -> str:
    listed = ", ".join(bad)
    return (
        f"screen_instance entries {listed} are invalid: each entry must be one "
        "template {name} of a listed variable (or leave screen_instance empty)."
    )


def mismatch_hint(templates: Iterable[NodeLike]) -> str:
    listed = ", ".join(templates_of(templates))
    return f"this screen is specific to {listed}: the shown instance does not match"


# ---- token rule ---------------------------------------------------------------------


def tokens(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return [t for t in _SEPARATOR.split(plain) if t]


def _digit_value(toks: list[str]) -> str | None:
    """The digits of a digit-only value, else None."""
    if toks and all(t.isdigit() for t in toks):
        return "".join(toks)
    return None


def verifiable(value: str) -> bool:
    """Long enough to be told apart on screen (>= 3 chars, >= 6 digits)."""
    toks = tokens(value)
    digits = _digit_value(toks)
    if digits is not None:
        return len(digits) >= MIN_DIGITS
    return sum(len(t) for t in toks) >= MIN_LETTERS


def _digits_match(value: str, digits: str) -> bool:
    """Same length: full equality. Different lengths (a country prefix): the
    trailing 9 digits, when both have at least 9."""
    if len(value) != len(digits) and min(len(value), len(digits)) >= TRAILING_DIGITS:
        return value[-TRAILING_DIGITS:] == digits[-TRAILING_DIGITS:]
    return value == digits


def value_shown_in(value: str, text: str) -> bool:
    """The token rule (module docstring); False for an unverifiable value."""
    if not verifiable(value):
        return False
    want = tokens(value)
    have = tokens(text)
    digits = _digit_value(want)
    if digits is not None:
        for start in range(len(have)):
            if start > 0 and have[start - 1].isdigit():
                continue  # left-bounded: the run starts here
            joined = ""
            for i in range(start, len(have)):
                if not have[i].isdigit():
                    break
                joined += have[i]
                # right-bounded: the run ends here (no digit token follows)
                bounded = i + 1 == len(have) or not have[i + 1].isdigit()
                if bounded and _digits_match(digits, joined):
                    return True
        return False
    n = len(want)
    return any(have[i : i + n] == want for i in range(len(have) - n + 1))


def value_equals(value: str, text: str) -> bool:
    """The instance node's whole text is the value: same tokens (a digit value:
    the node is only digits, compared by the digit rule). 'Paul' never equals
    'Paul, Marie et Jean' (a group conversation)."""
    if not verifiable(value):
        return False
    want = tokens(value)
    have = tokens(text)
    digits = _digit_value(want)
    if digits is not None:
        joined = _digit_value(have)
        return joined is not None and _digits_match(digits, joined)
    return have == want


def node_shows(node: UiNode, value: str, *, exact: bool = False) -> bool:
    match = value_equals if exact else value_shown_in
    return any(match(value, t) for t in (node.text, node.content_desc) if t)


# ---- screen -------------------------------------------------------------------------


def in_scrollable(node: UiNode) -> bool:
    cur: UiNode | None = node
    while cur is not None:
        if cur.scrollable:
            return True
        cur = cur.parent
    return False


def candidate_nodes(root: UiNode) -> list[UiNode]:
    """Nodes that may show an instance: not editable (what Atlas typed), not the
    system UI, not inside a scrollable container (message history, lists)."""
    return [
        n
        for n in iter_nodes(root)
        if not n.editable
        and n.package != SYSTEMUI_PACKAGE
        and (n.text or n.content_desc)
        and not in_scrollable(n)
    ]


def value_of(name: str, variables: Mapping[str, VariableValue]) -> str | None:
    """Text to look for; None when it can never be checked (Secret, missing)."""
    value = variables.get(name)
    if value is None or isinstance(value, Secret):
        return None
    if isinstance(value, File):
        return os.path.basename(value.path)
    return value


def resolve_instance_node(selector: Selector, root: UiNode) -> UiNode | None:
    """The node a text-less instance selector designates. Strict: a selector with
    a resource id designates only a node with that id (several: the one at the
    same structural path, else none); without id, the structural path."""
    nodes = list(iter_nodes(root))
    path = selector.structural_path
    if selector.resource_id:
        cands = [n for n in nodes if n.resource_id == selector.resource_id]
        if len(cands) > 1:
            cands = [n for n in cands if path and structural_path(n) == path]
        return cands[0] if len(cands) == 1 else None
    if path:
        return next((n for n in nodes if structural_path(n) == path), None)
    return None


def _shown(node: InstanceNode, value: str, root: UiNode) -> bool:
    if node.selector is not None:
        found = resolve_instance_node(node.selector, root)
        if found is None or found.editable:
            return False
        return node_shows(found, value, exact=True)
    return any(node_shows(n, value) for n in candidate_nodes(root))


def _text_nodes(root: UiNode) -> list[UiNode]:
    """Every non-editable node with a text, scrollable containers included (a
    header inside a collapsing toolbar); the system UI (clock) is left out."""
    return [
        n
        for n in iter_nodes(root)
        if not n.editable
        and n.package != SYSTEMUI_PACKAGE
        and (n.text or n.content_desc)
    ]


def instance_snapshot(nodes: Iterable[NodeLike], root: UiNode) -> str | None:
    """What shows the instance right now: the texts of the instance nodes (for a
    template without node, of every non-editable text node). Two equal snapshots
    mean the same instance is on screen, even when its value cannot be verified.
    None when an instance node designates nothing: that proves nothing."""
    parts: list[str] = []
    for item in nodes:
        node = as_node(item)
        if node.selector is not None:
            found = resolve_instance_node(node.selector, root)
            if found is None:
                return None
            shown = [found]
        else:
            shown = _text_nodes(root)
        parts.append("\x1f".join(f"{n.text}\x1e{n.content_desc}" for n in shown))
    return "\x1d".join(parts)


def instance_shown(
    nodes: Iterable[NodeLike], variables: Mapping[str, VariableValue], root: UiNode
) -> bool:
    """Every template's rendered value is shown ([] = generic screen: True)."""
    for item in nodes:
        node = as_node(item)
        m = TEMPLATE.fullmatch(node.template.strip())
        value = value_of(m.group(1), variables) if m else None
        if value is None or not _shown(node, value, root):
            return False
    return True


def detect_instance_nodes(
    names: Sequence[str], variables: Mapping[str, VariableValue], root: UiNode
) -> list[tuple[str, UiNode]]:
    """Automatic detection, only when reliable: for each text variable (never a
    Secret or File) with a verifiable value, the ONE candidate node showing it.
    Zero or several such nodes: nothing (when unsure, do nothing)."""
    found: list[tuple[str, UiNode]] = []
    candidates: list[UiNode] | None = None
    for name in dict.fromkeys(names):
        value = variables.get(name)
        if not isinstance(value, str) or not verifiable(value):
            continue
        if candidates is None:
            candidates = candidate_nodes(root)
        shown = [n for n in candidates if node_shows(n, value)]
        if len(shown) == 1:
            found.append(("{" + name + "}", shown[0]))
    return found
