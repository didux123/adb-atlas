"""Turn a raw observation into an ObsContext (parse, fingerprint, match the atlas)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from adb_atlas.contract import Observation
from adb_atlas.engine import serve
from adb_atlas.engine.state import ObsContext
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.screen.parse import (
    InvalidDump,
    field_texts,
    fixed_texts,
    is_loading,
    local_state,
    parse_dump,
    scroll_content,
    without_keyboard,
)

if TYPE_CHECKING:
    from adb_atlas.atlas import AtlasConfig

LOADING = "loading"
INVALID = "invalid dump"


# waits in a row on a screen that looks loading, then it is handled as it is (a
# progress bar can be part of the page)
MAX_LOADING_WAITS = 4
# waits in a row without any app element in the dump, then the run fails
MAX_UNREADABLE_WAITS = 8
UNREADABLE = (
    "no readable screen: the phone may be locked, or it only shows the system interface"
)


@dataclass
class Patience:
    """Observes for one run, and stops waiting for ever on the same problem."""

    loading: int = 0
    unreadable: int = 0

    def observe(
        self, obs: Observation, store: AtlasStore, config: AtlasConfig
    ) -> ObsContext | str:
        accept = self.loading >= MAX_LOADING_WAITS
        ctx = observe(obs, store, config, accept_loading=accept)
        self.loading = self.loading + 1 if ctx == LOADING else 0
        self.unreadable = self.unreadable + 1 if ctx == INVALID else 0
        return ctx

    @property
    def exhausted(self) -> bool:
        return self.unreadable > MAX_UNREADABLE_WAITS


def observe(
    obs: Observation,
    store: AtlasStore,
    config: AtlasConfig,
    *,
    accept_loading: bool = False,
) -> ObsContext | str:
    """The observation's context, or the reason to wait (invalid dump, loading).
    `accept_loading`: a screen that looks loading is handled as any other."""
    try:
        root = parse_dump(obs.ui_dump)
    except InvalidDump:
        return INVALID
    page = without_keyboard(root)
    if is_loading(page) and not accept_loading:
        return LOADING
    fp = serve.fingerprint(page, obs, config.sparse_min_interactive)
    screen = store.match_screen(
        fp, obs.package, obs.activity, config.similarity_threshold
    )
    if screen is not None:
        store.touch_screen(screen.id, obs.locale, obs.app_version)
    return ObsContext(
        obs=obs,
        root=root,
        fp=fp,
        screen=screen,
        # closing the keyboard is an effect, though the page stays the same
        state=local_state(page) + ("" if page is root else "+keyboard"),
        content=scroll_content(page),
        fields=field_texts(page),
        texts=fixed_texts(page),
    )
