"""Structural, language-agnostic screen fingerprint.

Texts are ignored: only classes, resource ids, interaction flags and coarse position
count. Subtrees repeated under a scrollable container (list rows) collapse to one copy,
so list length and content do not change the fingerprint.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

import imagehash
from PIL import Image

from adb_atlas.screen.parse import UiNode, interactive_nodes, iter_nodes

_GRID = 3


@dataclass(frozen=True)
class Fingerprint:
    key: str
    paths: frozenset[str]
    sparse: bool
    # paths of the elements drawn over another interactive one (see `_covering`)
    covering: frozenset[str] = frozenset()


def _short_class(class_name: str) -> str:
    return class_name.rsplit(".", 1)[-1]


def _cell(node: UiNode, screen_size: tuple[int, int]) -> str:
    x1, y1, x2, y2 = node.bounds
    width, height = max(screen_size[0], 1), max(screen_size[1], 1)
    col = min(max((x1 + x2) // 2 * _GRID // width, 0), _GRID - 1)
    row = min(max((y1 + y2) // 2 * _GRID // height, 0), _GRID - 1)
    return f"r{row}c{col}"


def _signature(node: UiNode, cell: str | None) -> str:
    flags = "".join(
        letter
        for letter, on in (
            ("c", node.clickable),
            ("e", node.editable),
            ("s", node.scrollable),
            ("k", node.checkable),
        )
        if on
    )
    parts = [_short_class(node.class_name), node.resource_id, flags]
    if cell is not None:
        parts.append(cell)
    return "|".join(parts)


def _is_interactive(node: UiNode) -> bool:
    return (
        node.clickable
        or node.long_clickable
        or node.editable
        or node.checkable
        or node.scrollable
    )


# a container as large as the window is a layout layer, not something on top
_LAYER_AREA = 0.9


def _covering(
    placed: list[tuple[str, UiNode]], root: UiNode, screen_size: tuple[int, int]
) -> frozenset[str]:
    """Paths of the elements that hide the centre of an interactive one drawn before
    them: the touch would reach them instead (a sheet, a popup, a banner)."""
    centres = []
    for n in iter_nodes(root):
        x1, y1, x2, y2 = n.bounds
        if _is_interactive(n) and not n.scrollable and x2 > x1 and y2 > y1:
            centres.append((n, (x1 + x2) // 2, (y1 + y2) // 2))
    out: set[str] = set()
    layer = _LAYER_AREA * screen_size[0] * screen_size[1]
    for path, node in placed:
        x1, y1, x2, y2 = node.bounds
        if not node.clickable and (
            (x2 - x1) * (y2 - y1) >= layer
            or not any(_is_interactive(n) for n in iter_nodes(node))
        ):
            continue
        for under, x, y in centres:
            if under.index >= node.index:
                break
            if x1 <= x < x2 and y1 <= y < y2 and not _inside(node, under):
                out.add(path)
                break
    return frozenset(out)


def _inside(node: UiNode, ancestor: UiNode) -> bool:
    cur = node.parent
    while cur is not None:
        if cur is ancestor:
            return True
        cur = cur.parent
    return False


def _collect(
    node: UiNode,
    prefix: str,
    screen_size: tuple[int, int],
    out: set[str],
    placed: list[tuple[str, UiNode]],
) -> None:
    path = (
        f"{prefix}/{_signature(node, _cell(node, screen_size))}"
        if prefix
        else (_signature(node, _cell(node, screen_size)))
    )
    out.add(path)
    placed.append((path, node))
    _collect_children(node, path, screen_size, out, placed)


def _collect_children(
    node: UiNode,
    path: str,
    screen_size: tuple[int, int],
    out: set[str],
    placed: list[tuple[str, UiNode]],
) -> None:
    if not node.scrollable:
        for child in node.children:
            _collect(child, path, screen_size, out, placed)
        return
    seen: set[frozenset[str]] = set()
    for row in node.children:
        sub: set[str] = set()
        _collect_row(row, path, sub, always=True)
        shape = frozenset(sub)
        if shape not in seen:
            seen.add(shape)
            out |= sub


def _collect_row(
    node: UiNode, prefix: str, out: set[str], always: bool = False
) -> None:
    """Canonical row: own signature plus interactive descendants only, no cell."""
    keep = always or _is_interactive(node)
    path = prefix
    if keep:
        path = f"{prefix}/{_signature(node, None)}"
        out.add(path)
    if node.scrollable:
        nested: set[str] = set()
        seen: set[frozenset[str]] = set()
        for row in node.children:
            sub: set[str] = set()
            _collect_row(row, path, sub, always=True)
            shape = frozenset(sub)
            if shape not in seen:
                seen.add(shape)
                nested |= sub
        out |= nested
    else:
        for child in node.children:
            _collect_row(child, path, out)


def compute_fingerprint(
    root: UiNode,
    package: str,
    activity: str | None,
    screen_size: tuple[int, int],
    screenshot: bytes | None = None,
    sparse_min_interactive: int = 3,
) -> Fingerprint:
    if screenshot is not None and len(interactive_nodes(root)) < sparse_min_interactive:
        with Image.open(io.BytesIO(screenshot)) as image:
            digest = str(imagehash.phash(image))
        return Fingerprint(
            key=f"phash:{package}:{digest}",
            paths=frozenset({f"phash:{digest}"}),
            sparse=True,
        )
    paths: set[str] = set()
    placed: list[tuple[str, UiNode]] = []
    for child in root.children:
        _collect(child, "", screen_size, paths, placed)
    body = "\n".join(sorted(paths))
    key = hashlib.sha256(f"{package}|{activity or ''}|{body}".encode()).hexdigest()
    return Fingerprint(
        key=key,
        paths=frozenset(paths),
        sparse=False,
        covering=_covering(placed, root, screen_size),
    )


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    """Jaccard similarity; two empty sets give 0.0."""
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)
