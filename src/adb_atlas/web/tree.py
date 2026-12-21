"""Spanning forest of an app's screens, for the collapsible tree view."""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any

from adb_atlas.knowledge.store import ScreenRecord


@dataclass
class TreeNode:
    screen_id: int
    name: str
    is_obstacle: bool
    children: list[TreeNode] = field(default_factory=list)
    links: list[int] = field(default_factory=list)  # edges to already-shown screens


def _default_root(
    screens: list[ScreenRecord], transitions: list[dict[str, Any]]
) -> int:
    launches: Counter[int] = Counter()
    for t in transitions:
        if (t.get("action") or {}).get("type") == "launch_app":
            launches[t["to_screen"]] += t.get("count", 1)
    known = {s.id for s in screens}
    ranked = [(n, sid) for sid, n in launches.items() if sid in known]
    if ranked:
        # most frequent; ties go to the earliest screen
        return max(ranked, key=lambda p: (p[0], -p[1]))[1]
    return min(s.id for s in screens)  # ids grow with first_seen


def build_tree(
    screens: list[ScreenRecord],
    transitions: list[dict[str, Any]],
    root_id: int | None = None,
) -> list[TreeNode]:
    if not screens:
        return []
    by_id = {s.id: s for s in screens}
    out: dict[int, list[int]] = {}
    for t in transitions:
        a, b = t["from_screen"], t["to_screen"]
        if a in by_id and b in by_id and a != b:
            targets = out.setdefault(a, [])
            if b not in targets:
                targets.append(b)

    placed: dict[int, TreeNode] = {}

    def make(sid: int) -> TreeNode:
        s = by_id[sid]
        node = TreeNode(sid, s.name, s.is_obstacle)
        placed[sid] = node
        return node

    def grow(start: int) -> TreeNode:
        top = make(start)
        queue = deque([top])
        while queue:
            node = queue.popleft()
            for target in out.get(node.screen_id, []):
                if target in placed:
                    node.links.append(target)
                else:
                    child = make(target)
                    node.children.append(child)
                    queue.append(child)
        return top

    start = root_id if root_id in by_id else _default_root(screens, transitions)
    roots = [grow(start)]
    for s in sorted(screens, key=lambda s: s.id):
        if s.id not in placed:
            roots.append(grow(s.id))
    return roots
