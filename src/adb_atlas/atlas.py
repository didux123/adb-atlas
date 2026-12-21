"""Entry point: configuration and run factory."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta

from adb_atlas.ai.navigator import LiteLLMNavigator
from adb_atlas.ai.schema import Navigator
from adb_atlas.contract import VariableValue
from adb_atlas.engine.run import Run
from adb_atlas.engine.serve import mask_variables
from adb_atlas.knowledge.store import AtlasStore

_FALSE = {"0", "false", "no", "off"}


@dataclass
class AtlasConfig:
    db_url: str
    model: str | None = None
    vision: bool = True
    similarity_threshold: float = 0.85
    max_steps: int = 30
    loop_threshold: int = 3
    max_consecutive_failures: int = 2
    run_timeout: timedelta = field(default_factory=lambda: timedelta(minutes=30))
    sparse_min_interactive: int = 3
    max_scrolls: int = 15  # swipes re-served per screen visit to reveal a target

    @classmethod
    def from_env(cls) -> AtlasConfig:
        """Read ATLAS_DB_URL (required), ATLAS_MODEL and ATLAS_VISION (1/0, default 1)."""
        db_url = os.environ.get("ATLAS_DB_URL")
        if not db_url:
            raise ValueError("ATLAS_DB_URL is not set")
        vision = os.environ.get("ATLAS_VISION", "1").strip().lower() not in _FALSE
        return cls(
            db_url=db_url, model=os.environ.get("ATLAS_MODEL") or None, vision=vision
        )


class Atlas:
    def __init__(
        self,
        config: AtlasConfig,
        navigator: Navigator | None = None,
        store: AtlasStore | None = None,
    ) -> None:
        if navigator is None:
            if not config.model:
                raise ValueError(
                    "AtlasConfig.model is required when no navigator is given"
                )
            navigator = LiteLLMNavigator(config.model, config.vision)
        self.config = config
        self.navigator = navigator
        self.store = store if store is not None else AtlasStore(config.db_url)

    @classmethod
    def from_env(cls) -> Atlas:
        return cls(AtlasConfig.from_env())

    def start_run(
        self, device_id: str, goal: str, variables: Mapping[str, VariableValue]
    ) -> Run:
        if not goal.strip():
            raise ValueError("goal must not be empty")
        self.store.expire_stale_runs(self.config.run_timeout)
        run_id = self.store.create_run(device_id, goal, mask_variables(variables))
        return Run(
            run_id=run_id,
            device_id=device_id,
            goal=goal,
            variables=variables,
            config=self.config,
            store=self.store,
            navigator=self.navigator,
        )
