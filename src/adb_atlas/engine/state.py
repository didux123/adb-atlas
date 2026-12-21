"""In-memory state of a run: active recipe, pending action, observation context."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from adb_atlas.contract import Observation
from adb_atlas.knowledge.store import ScreenRecord
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.fingerprint import Fingerprint
from adb_atlas.screen.parse import UiNode, iter_nodes

Source = Literal["atlas", "ai"]


@dataclass
class Recipe:
    """The policy being served on its screen, one step at a time."""

    policy_id: int
    screen_id: int
    steps: list[RecipeStep]
    completes_goal: bool
    source: Source
    scope: str  # "goal" or "global" (obstacle)
    pos: int = 0  # next step to serve
    scrolls: int = 0  # swipes re-served in this screen visit (scroll-until-visible)
    terminal: int | None = None  # screen proving the goal reached (completes_goal)
    claims_goal: bool = False  # AI said its steps reach the goal: verify, then learn


@dataclass
class Resume:
    """An AI consultation answered by a `query`: asked again, in the same mode, on
    the next observation of the same screen (with the query result)."""

    mode: Literal["ask", "repair", "extend"]
    ident: str
    hint: str | None
    recipe: Recipe | None = None  # repair / extend: the recipe being worked on


@dataclass
class Pending:
    """Last served recipe step, learned from at the next observation."""

    step: RecipeStep
    policy_id: int
    scope: str
    row_id: int
    screen_id: int
    ident: str
    state: str
    fields: str = ""  # editable-field texts hash when served (run memory only)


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


class Ledger:
    """Steps executed in this run (by run_step row), for confirmation at finish.

    A served step is executed once a later observation showed it took effect or the
    caller reported it ok; a report failure or an unchanged screen takes it back.
    """

    def __init__(self) -> None:
        self._rows: dict[int, tuple[int, str]] = {}  # row → (policy, scope)

    def mark(self, pending: Pending) -> None:
        self._rows.setdefault(pending.row_id, (pending.policy_id, pending.scope))

    def unmark(self, row_id: int) -> None:
        self._rows.pop(row_id, None)

    def _ordered(self) -> list[tuple[int, str]]:
        return [self._rows[row] for row in sorted(self._rows)]

    def policy_ids(self) -> list[int]:
        return list(dict.fromkeys(policy for policy, _ in self._ordered()))

    def last_goal_policy(self) -> int | None:
        """Last executed goal-scoped policy (never a global obstacle)."""
        goal = [policy for policy, scope in self._ordered() if scope == "goal"]
        return goal[-1] if goal else None
