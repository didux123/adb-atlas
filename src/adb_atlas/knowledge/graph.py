"""Read-only rules over an app's recorded graph (screens + transitions)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from typing import Any

from adb_atlas.knowledge.store import ScreenRecord


def default_root(
    screens: list[ScreenRecord],
    transitions: list[dict[str, Any]],
    instance_screens: Collection[int] = (),
) -> int | None:
    """The app's home: a screen the AI flagged as the app's main screen (most hits,
    then lowest id); else the target of the most frequent `launch_app` transition
    (unreliable alone: apps may resume their last screen), else the lowest screen
    id (ids grow with first_seen). None without screens. A flag on one of
    `instance_screens` (screens specific to a variable instance) is ignored."""
    if not screens:
        return None
    homes = effective_homes(screens, instance_screens)
    if homes:
        return min(homes, key=lambda s: (-s.hits, s.id)).id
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


def effective_homes(
    screens: list[ScreenRecord], instance_screens: Collection[int] = ()
) -> list[ScreenRecord]:
    """Screens flagged home that count: never an instance screen (a flag set
    before the screen became specific to an instance is ignored)."""
    excluded = set(instance_screens)
    return [s for s in screens if s.is_home and s.id not in excluded]
