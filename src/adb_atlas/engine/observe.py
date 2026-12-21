"""Turn a raw observation into an ObsContext (parse, fingerprint, match the atlas)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from adb_atlas.contract import Observation
from adb_atlas.engine import serve
from adb_atlas.engine.state import ObsContext
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.screen.parse import (
    InvalidDump,
    field_texts,
    is_loading,
    local_state,
    parse_dump,
    scroll_content,
)

if TYPE_CHECKING:
    from adb_atlas.atlas import AtlasConfig


def observe(
    obs: Observation, store: AtlasStore, config: AtlasConfig
) -> ObsContext | str:
    """The observation's context, or the reason to wait (invalid dump, loading)."""
    try:
        root = parse_dump(obs.ui_dump)
    except InvalidDump:
        return "invalid dump"
    if is_loading(root):
        return "loading"
    fp = serve.fingerprint(root, obs, config.sparse_min_interactive)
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
        state=local_state(root),
        content=scroll_content(root),
        fields=field_texts(root),
    )
