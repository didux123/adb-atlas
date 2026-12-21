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


@dataclass
class ObsContext:
    """Everything known about the observation being handled."""

    obs: Observation
    root: UiNode
    fp: Fingerprint
    screen: ScreenRecord | None
    state: str
    content: str = ""  # scroll_content hash: run memory only, never stored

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
