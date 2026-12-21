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

from adb_atlas.screen.parse import UiNode, interactive_nodes

_GRID = 3


@dataclass(frozen=True)
class Fingerprint:
    key: str
    paths: frozenset[str]
    sparse: bool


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


def _collect(
    node: UiNode, prefix: str, screen_size: tuple[int, int], out: set[str]
) -> None:
    path = (
        f"{prefix}/{_signature(node, _cell(node, screen_size))}"
        if prefix
        else (_signature(node, _cell(node, screen_size)))
    )
    out.add(path)
    _collect_children(node, path, screen_size, out)


def _collect_children(
    node: UiNode, path: str, screen_size: tuple[int, int], out: set[str]
) -> None:
    if not node.scrollable:
        for child in node.children:
            _collect(child, path, screen_size, out)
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
    for child in root.children:
        _collect(child, "", screen_size, paths)
    body = "\n".join(sorted(paths))
    key = hashlib.sha256(f"{package}|{activity or ''}|{body}".encode()).hexdigest()
    return Fingerprint(key=key, paths=frozenset(paths), sparse=False)


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    """Jaccard similarity; two empty sets give 0.0."""
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)
