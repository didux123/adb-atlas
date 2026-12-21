"""Build selectors from nodes and resolve them on later (possibly foreign) screens."""

import re
from collections.abc import Mapping

from adb_atlas.contract import Selector, VariableValue
from adb_atlas.screen.parse import UiNode, iter_nodes, shows_hint
from adb_atlas.templates import render, templatize

_TEMPLATE = re.compile(r"\{\w+\}")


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


def build_selector(
    node: UiNode, variables: Mapping[str, VariableValue], locale: str | None
) -> Selector:
    return Selector(
        resource_id=node.resource_id or None,
        structural_path=structural_path(node),
        text=templatize(node.text, variables)
        if node.text and not shows_hint(node)
        else None,
        content_desc=templatize(node.content_desc, variables)
        if node.content_desc
        else None,
        class_name=node.class_name or None,
        locale=locale,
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


def resolve_selector(
    sel: Selector,
    root: UiNode,
    variables: Mapping[str, VariableValue],
    locale: str | None,
) -> UiNode | None:
    """Find the node a selector designates, or None. Never raises."""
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
    if templated:  # templated selectors must verify text at every stage
        check = _text_matches
    elif has_text and same_locale:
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
