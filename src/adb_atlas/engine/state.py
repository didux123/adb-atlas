"""In-memory state of a run: active recipe, pending action, observation context."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Literal

from adb_atlas.contract import Observation
from adb_atlas.instance import InstanceNode
from adb_atlas.knowledge.store import ScreenRecord
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.fingerprint import Fingerprint
from adb_atlas.screen.parse import UiNode, interactive_nodes, iter_nodes
from adb_atlas.screen.selector import inner_label, structural_path

Source = Literal["atlas", "ai"]


@dataclass
class AdjustRun:
    """The consecutive adjust steps being served (task 22): nothing else is served
    before they were all read again, unchanged, on a later observation."""

    moves: int = 0  # actions served since the last reading of them all
    total: int = 0
    passes: int = 0  # times they were read again
    deferred: set[int] = field(default_factory=set)  # positions put off once
    retry: bool = False  # one was put off in this pass


@dataclass
class Recipe:
    """The policy being served on its screen, one step at a time.

    `policy_id` None: a serve-only recipe (an AI answer for this visit that was
    not stored, see Discovery._start_ai_recipe); it is never confirmed or failed.
    """

    policy_id: int | None
    screen_id: int
    steps: list[RecipeStep]
    completes_goal: bool
    source: Source
    scope: str  # "goal" or "global" (obstacle)
    pos: int = 0  # next step to serve
    scrolls: int = 0  # swipes re-served in this screen visit (scroll-until-visible)
    terminal: int | None = None  # screen proving the goal reached (completes_goal)
    claims_goal: bool = False  # AI said its steps reach the goal: verify, then learn
    # goal variables the screen is specific to, with the node showing each
    instance: tuple[InstanceNode, ...] = ()
    # replayed from the atlas: the instance is checked again before each step
    check_instance: bool = False
    # serve-only recipe: the stored goal policy of the screen it stands in for,
    # marked served with it (a cycle never replays that policy blindly)
    shadow: int | None = None
    # never stored, on any path (replace after repair, extend, merge): R1 cycle
    # consults and answers given while the instance was not shown
    serve_only: bool = False
    # pinned when the recipe (or its instance) starts on the screen: the instance
    # was verified then (every later step requires it again), else the snapshot
    # of what showed it (every later step requires the same, see Instances)
    instance_verified: bool = False
    instance_snapshot: str | None = None
    adjusts: AdjustRun = field(default_factory=AdjustRun)


@dataclass
class Resume:
    """An AI consultation answered by a `query`: asked again, in the same mode, on
    the next observation of the same screen (with the query result)."""

    mode: Literal["ask", "repair", "extend"]
    ident: str
    hint: str | None
    recipe: Recipe | None = None  # repair / extend: the recipe being worked on
    serve_only: bool = False  # ask: the answer is served, never stored


@dataclass(frozen=True)
class Touched:
    """The element a tap was served on, and what was shown then (run memory only)."""

    path: str
    label: str
    count: int  # interactive elements of the screen under that label
    own_label: bool  # the label is the element's, not one shown inside it
    locale: str | None


@dataclass
class Pending:
    """Last served recipe step, learned from at the next observation."""

    step: RecipeStep
    policy_id: int | None  # None: serve-only recipe
    scope: str
    row_id: int
    screen_id: int
    ident: str
    state: str
    fields: str = ""  # editable-field texts hash when served (run memory only)
    touched: Touched | None = None


def _words(label: str) -> str:
    """The label without digits, spaces and punctuation."""
    kept = (c for c in label if unicodedata.category(c)[0] not in "NPZC")
    return "".join(kept).casefold()


@dataclass
class ObsContext:
    """Everything known about the observation being handled."""

    obs: Observation
    root: UiNode
    fp: Fingerprint
    screen: ScreenRecord | None
    state: str
    content: str = ""  # scroll_content hash: run memory only, never stored
    fields: str = ""  # field_texts hash: run memory only, never stored

    @property
    def ident(self) -> str:
        """Screen identity inside a run: matched screen id, else fingerprint key."""
        return f"screen:{self.screen.id}" if self.screen else f"fp:{self.fp.key}"

    @property
    def screen_id(self) -> int | None:
        return self.screen.id if self.screen else None

    @property
    def name(self) -> str | None:
        return self.screen.name if self.screen else None

    def node(self, index: int) -> UiNode | None:
        return next((n for n in iter_nodes(self.root) if n.index == index), None)

    def touched(self, node: UiNode) -> Touched:
        label = inner_label(node)
        return Touched(
            path=structural_path(node),
            label=label,
            count=self._shown(label),
            own_label=bool(node.text or node.content_desc),
            locale=self.obs.locale,
        )

    def relabelled(self, touched: Touched | None) -> bool:
        """The touched element is still there, under another label. Not when its old
        label only moved (a list that reordered), nor when only digits changed (a
        clock, a counter): the touch may have done nothing."""
        if touched is None:
            return False
        node = next(
            (n for n in iter_nodes(self.root) if structural_path(n) == touched.path),
            None,
        )
        if node is None or _words(inner_label(node)) == _words(touched.label):
            return False
        return self._shown(touched.label) < touched.count

    def _shown(self, label: str) -> int:
        return sum(inner_label(n) == label for n in interactive_nodes(self.root))


class Ledger:
    """Steps executed in this run (by run_step row), for confirmation at finish.

    A served step is executed once a later observation showed it took effect or the
    caller reported it ok; a report failure or an unchanged screen takes it back.
    """

    def __init__(self) -> None:
        # row → (policy, scope); policy None: a serve-only recipe's step
        self._rows: dict[int, tuple[int | None, str]] = {}

    def mark(self, pending: Pending) -> None:
        self._rows.setdefault(pending.row_id, (pending.policy_id, pending.scope))

    def unmark(self, row_id: int) -> None:
        self._rows.pop(row_id, None)

    def _ordered(self) -> list[tuple[int | None, str]]:
        return [self._rows[row] for row in sorted(self._rows)]

    def policy_ids(self) -> list[int]:
        """Stored policies to confirm (serve-only steps have none)."""
        ordered = (policy for policy, _ in self._ordered() if policy is not None)
        return list(dict.fromkeys(ordered))

    def last_goal_policy(self) -> int | None:
        """Last executed goal-scoped policy (never a global obstacle). None also
        when the last goal step was served only: the goal is then credited to no
        stored policy (an earlier one did not complete it)."""
        goal = [policy for policy, scope in self._ordered() if scope == "goal"]
        return goal[-1] if goal else None
