"""Read-only rules over an app's recorded graph (screens + transitions)."""

from __future__ import annotations

from collections import Counter
from typing import Any

from adb_atlas.knowledge.store import ScreenRecord


def default_root(
    screens: list[ScreenRecord], transitions: list[dict[str, Any]]
) -> int | None:
    """The app's home: target of the most frequent `launch_app` transition, else
    its lowest screen id (ids grow with first_seen). None without screens."""
    if not screens:
        return None
    launches: Counter[int] = Counter()
    for t in transitions:
        if (t.get("action") or {}).get("type") == "launch_app":
            launches[t["to_screen"]] += t.get("count", 1)
    known = {s.id for s in screens}
    ranked = [(n, sid) for sid, n in launches.items() if sid in known]
    if ranked:
        # most frequent; ties go to the earliest screen
        return max(ranked, key=lambda p: (p[0], -p[1]))[1]
    return min(s.id for s in screens)
