"""Spanning forest of an app's screens, for the collapsible tree view."""

from __future__ import annotations

from collections import deque
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

from adb_atlas.knowledge.graph import default_root
from adb_atlas.knowledge.store import ScreenRecord


@dataclass
class TreeNode:
    screen_id: int
    name: str
    is_obstacle: bool
    is_home: bool = False  # the app's main screen per the AI (task 18)
    children: list[TreeNode] = field(default_factory=list)
    links: list[int] = field(default_factory=list)  # edges to already-shown screens


def build_tree(
    screens: list[ScreenRecord],
    transitions: list[dict[str, Any]],
    root_id: int | None = None,
    instance_screens: Collection[int] = (),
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
        home = s.is_home and sid not in instance_screens  # as home_screen() counts
        node = TreeNode(sid, s.name, s.is_obstacle, home)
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

    start = (
        root_id
        if root_id in by_id
        else default_root(screens, transitions, instance_screens)
    )
    assert start is not None
    roots = [grow(start)]
    for s in sorted(screens, key=lambda s: s.id):
        if s.id not in placed:
            roots.append(grow(s.id))
    return roots
