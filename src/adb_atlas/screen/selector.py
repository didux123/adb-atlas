"""Build selectors from nodes and resolve them on later (possibly foreign) screens."""

import re
from collections.abc import Mapping

from adb_atlas.contract import Selector, VariableValue
from adb_atlas.screen.parse import UiNode, iter_nodes, shows_hint
from adb_atlas.templates import render, templatize

_TEMPLATE = re.compile(r"\{\w+\}")
_RANK = re.compile(r"\[\d+\]")
# ids shared by the buttons of every app's dialogs (button1, button2...): they say
# nothing of what the button does, only its label does
DIALOG_BUTTON = "android:id/button"


def _short_class(class_name: str) -> str:
    return class_name.rsplit(".", 1)[-1]


def structural_path(node: UiNode) -> str:
    """`#<anchor_id>/Class[rank]/...` from the nearest ancestor with a resource id.

    Without such an ancestor the path starts at the root and has no `#` prefix.
    """
    segments: list[str] = []
    anchor = ""
    cur: UiNode | None = node
    while cur is not None and cur.parent is not None:  # stop before synthetic root
        segments.append(f"{_short_class(cur.class_name)}[{cur.sibling_rank}]")
        cur = cur.parent
        if cur.resource_id:
            anchor = cur.resource_id
            break
    path = "/".join(reversed(segments))
    return f"#{anchor}/{path}" if anchor else path


def row_label(node: UiNode) -> str:
    """First text shown inside an element (a title comes before its details), else
    first description. Texts without a letter (a badge) come last."""
    inside = [n for n in iter_nodes(node) if not n.editable]
    shown = [n.text for n in inside] + [n.content_desc for n in inside]
    shown = [" ".join(s.split()) for s in shown if s.strip()]
    return next((s for s in shown if any(c.isalpha() for c in s)), "".join(shown[:1]))


def is_row(node: UiNode) -> bool:
    """An element of a scrolling list that only its rank tells from the others: no
    id, or one that several share."""
    if node.scrollable or node.editable:
        return False
    area = node.parent
    while area is not None and not area.scrollable:
        area = area.parent
    if area is None:
        return False
    if not node.resource_id:
        return True
    return sum(n.resource_id == node.resource_id for n in iter_nodes(area)) > 1


def _shape(path: str) -> str:
    """A structural path without the ranks."""
    return _RANK.sub("", path)


def _find_row(
    sel: Selector, root: UiNode, variables: Mapping[str, VariableValue]
) -> UiNode | None:
    """The row showing the learned label; between several, the one at the learned
    rank, else None."""
    try:
        wanted = _norm(render(sel.row_text or "", variables))
    except KeyError:
        return None
    shape = _shape(sel.structural_path or "")
    found = [
        n
        for n in iter_nodes(root)
        if (n.resource_id or None) == sel.resource_id
        and (n.class_name or None) == sel.class_name
        and _norm(row_label(n)) == wanted
        and _shape(structural_path(n)) == shape
    ]
    if len(found) > 1:
        found = [n for n in found if structural_path(n) == sel.structural_path]
    return found[0] if found else None


def build_selector(
    node: UiNode,
    variables: Mapping[str, VariableValue],
    locale: str | None,
    *,
    positional: bool = False,
) -> Selector:
    """`positional`: the element is meant by its place (first photo of a picker),
    its label changes: not kept. Ignored for a dialog button and for a label naming
    a variable: there the label says what the element is."""
    text = desc = None
    if node.text and not shows_hint(node):
        text = templatize(node.text, variables)
    if node.content_desc:
        desc = templatize(node.content_desc, variables)
    named = any(_TEMPLATE.search(v) for v in (text, desc) if v)
    row = row_label(node) if text is None and desc is None and is_row(node) else ""
    row = templatize(row, variables)
    named = named or bool(_TEMPLATE.search(row))
    placed = positional and not named and not node.resource_id.startswith(DIALOG_BUTTON)
    if placed:
        text = desc = None
        row = ""
    return Selector(
        resource_id=node.resource_id or None,
        structural_path=structural_path(node),
        text=text,
        content_desc=desc,
        class_name=node.class_name or None,
        locale=locale,
        row_text=row or None,
        positional=placed,
    )


def _norm(value: str) -> str:
    return value.strip().casefold()


def _rendered(
    sel: Selector, variables: Mapping[str, VariableValue]
) -> tuple[str | None, str | None]:
    """Rendered (text, desc); raises KeyError when a variable is missing."""
    text = render(sel.text, variables) if sel.text else None
    desc = render(sel.content_desc, variables) if sel.content_desc else None
    return text, desc


def _text_matches(node: UiNode, text: str | None, desc: str | None) -> bool:
    if text is not None and _norm(node.text) != _norm(text):
        return False
    return desc is None or _norm(node.content_desc) == _norm(desc)


def _label_matches(node: UiNode, text: str | None, desc: str | None) -> bool:
    """Same-locale check: an editable field's text is content (typed text or its
    hint), never a label, so only its description is compared."""
    return _text_matches(node, None if node.editable else text, desc)


def inner_label(node: UiNode) -> str:
    """Every label shown in an element, its own first (typed content excluded)."""
    shown = [node, *iter_nodes(node)]
    labels = [
        value for n in shown if not n.editable for value in (n.text, n.content_desc)
    ]
    return " | ".join(" ".join(value.split()) for value in labels if value.strip())


def make_strict(
    sel: Selector,
    label: str,
    own_label: bool,
    variables: Mapping[str, VariableValue],
) -> None:
    """From now on `sel` designates its element only under its label: the one it
    has, else the one shown inside the element (`own_label` False). A selector that
    already has one keeps it (another language). One without a label for an element
    that has its own is positional: any label is right, left as it is."""
    if not sel.text and not sel.content_desc and not sel.inner_text:
        if own_label:
            return
        sel.inner_text = templatize(label, variables) or None
    sel.strict = True


def _inner_matches(
    sel: Selector, node: UiNode, variables: Mapping[str, VariableValue]
) -> bool:
    if not sel.inner_text:
        return True
    try:
        return _norm(inner_label(node)) == _norm(render(sel.inner_text, variables))
    except KeyError:
        return False


def resolve_selector(
    sel: Selector,
    root: UiNode,
    variables: Mapping[str, VariableValue],
    locale: str | None,
    *,
    strict: bool = False,
) -> UiNode | None:
    """Find the node a selector designates, or None. Never raises.

    `strict` (popups and dialogs): the learned label must be the one shown, even
    when the languages differ or are unknown. Two dialogs often share the same
    structure, so another label may mean another action (OK / DELETE). It is
    implied by a standard dialog button id and by `sel.strict`.
    """
    if sel.row_text:
        node = _find_row(sel, root, variables)
    else:
        node = _resolve(sel, root, variables, locale, strict)
    if node is None or not _inner_matches(sel, node, variables):
        return None
    bare = not (sel.text or sel.content_desc or sel.inner_text or sel.row_text)
    if bare and not sel.positional and is_row(node) and row_label(node):
        return None  # learned before `row_text`: nothing says it is the right row
    return node


def _resolve(
    sel: Selector,
    root: UiNode,
    variables: Mapping[str, VariableValue],
    locale: str | None,
    strict: bool,
) -> UiNode | None:
    nodes = list(iter_nodes(root))
    templated = any(_TEMPLATE.search(v) for v in (sel.text, sel.content_desc) if v)
    try:
        text, desc = _rendered(sel, variables)
    except KeyError:
        if templated:
            return None  # a templated selector without its variable designates nothing
        text = desc = None
    has_text = bool(sel.text or sel.content_desc)
    # same language: a literal text designates that row, never "the first one"
    same_locale = bool(sel.locale) and bool(locale) and sel.locale == locale
    strict = strict or sel.strict or (sel.resource_id or "").startswith(DIALOG_BUTTON)
    if templated:  # templated selectors must verify text at every stage
        check = _text_matches
    elif has_text and (same_locale or strict):
        check = _label_matches
    else:
        check = None

    # 1. resource id (language independent)
    if sel.resource_id:
        cands = [n for n in nodes if n.resource_id == sel.resource_id]
        if check is not None:
            cands = [n for n in cands if check(n, text, desc)]
        elif len(cands) == 1:
            return cands[0]
        elif cands and has_text:
            cands = [n for n in cands if _text_matches(n, text, desc)] or cands
        if len(cands) > 1 and sel.structural_path:
            cands = [
                n for n in cands if structural_path(n) == sel.structural_path
            ] or cands
        if cands:
            return cands[0]

    # 2. structural path
    if sel.structural_path:
        for n in nodes:
            if structural_path(n) == sel.structural_path and (
                check is None or check(n, text, desc)
            ):
                return n

    # 3. text / description, only when language-safe
    if has_text and (templated or sel.locale is None or sel.locale == locale):
        for n in nodes:
            if _text_matches(n, text, desc):
                return n
    return None
