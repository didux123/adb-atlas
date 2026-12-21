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


def _collect(
    node: UiNode,
    prefix: str,
    screen_size: tuple[int, int],
    canonical: bool,
    out: set[str],
) -> None:
    sig = _signature(node, None if canonical else _cell(node, screen_size))
    path = f"{prefix}/{sig}" if prefix else sig
    out.add(path)
    if node.scrollable:
        seen: set[frozenset[str]] = set()
        for child in node.children:
            sub: set[str] = set()
            _collect(child, path, screen_size, True, sub)
            shape = frozenset(sub)
            if shape not in seen:
                seen.add(shape)
                out |= sub
    else:
        for child in node.children:
            _collect(child, path, screen_size, canonical, out)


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
        _collect(child, "", screen_size, False, paths)
    body = "\n".join(sorted(paths))
    key = hashlib.sha256(f"{package}|{activity or ''}|{body}".encode()).hexdigest()
    return Fingerprint(key=key, paths=frozenset(paths), sparse=False)


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    """Jaccard similarity; two empty sets give 0.0."""
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)
