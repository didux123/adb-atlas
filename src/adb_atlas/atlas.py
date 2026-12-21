"""Entry point: configuration and run factory."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from adb_atlas.ai.navigator import LiteLLMNavigator
from adb_atlas.ai.schema import Navigator
from adb_atlas.contract import (
    DeviceInfo,
    GenerateSpec,
    ResolvableSpec,
    VariableValue,
)
from adb_atlas.engine.navigate import NavigationRun, home_goal, navigation_goal
from adb_atlas.engine.run import Run
from adb_atlas.engine.serve import mask_variables
from adb_atlas.knowledge.graph import default_root
from adb_atlas.knowledge.store import AtlasStore, ScreenRecord

_FALSE = {"0", "false", "no", "off"}
# longest per-run timeout (start_run): a wait for an email, never "forever"
MAX_RUN_TIMEOUT = timedelta(days=7)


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
        self.config = config
        self._navigator = navigator
        self.store = store if store is not None else AtlasStore(config.db_url)

    @property
    def navigator(self) -> Navigator:
        """The AI, built on first use: graph navigation never needs one."""
        if self._navigator is None:
            if not self.config.model:
                raise ValueError(
                    "AtlasConfig.model is required when no navigator is given"
                )
            self._navigator = LiteLLMNavigator(self.config.model, self.config.vision)
        return self._navigator

    @classmethod
    def from_env(cls) -> Atlas:
        return cls(AtlasConfig.from_env())

    def start_run(
        self,
        device_id: str,
        goal: str,
        variables: Mapping[str, VariableValue],
        entity_vars: Sequence[str] = (),
        resolvables: Sequence[ResolvableSpec] = (),
        timeout: timedelta | None = None,
        generate: Sequence[GenerateSpec | str] = (),
        max_steps: int | None = None,
    ) -> Run:
        """Start a run. `entity_vars`: names of the variables that identify an
        entity (a contact, a user, a profile...): the AI is told that screens
        showing one specific entity must be declared instance-specific, and they
        feed the automatic detection. Each must be one of `variables`.

        `resolvables`: inputs the caller knows how to supply on request (an email
        or SMS code, a password...): the AI reuses their names in need_variable,
        so the caller can route each to its own resolver, then `run.provide()`.
        `timeout`: this run's inactivity timeout (default `config.run_timeout`),
        e.g. longer when waiting for an email; at most 7 days.

        `generate`: variables Atlas may create itself when a field needs them (a
        bare str is a "text" one): text values are written by the AI (screen
        constraints, `GenerateSpec.hint`), passwords and codes drawn locally and
        kept as Secret; read them with `run.generated`. None may be a given
        variable or a resolvable. `max_steps`: this run's step limit (default
        `config.max_steps`)."""
        if not goal.strip():
            raise ValueError("goal must not be empty")
        if isinstance(entity_vars, str):
            entity_vars = [entity_vars]
        unknown = [name for name in entity_vars if name not in variables]
        if unknown:
            raise ValueError(f"entity_vars not in variables: {', '.join(unknown)}")
        names = [spec.name for spec in resolvables]
        if len(names) != len(set(names)):
            raise ValueError("duplicate resolvable names")
        specs = [GenerateSpec(name=g) if isinstance(g, str) else g for g in generate]
        gen_names = [g.name for g in specs]
        if len(gen_names) != len(set(gen_names)):
            raise ValueError("duplicate generate names")
        taken = [n for n in gen_names if n in variables or n in names]
        if taken:
            raise ValueError(
                f"generate names already given or resolvable: {', '.join(taken)}"
            )
        if max_steps is not None and max_steps < 1:
            raise ValueError("max_steps must be at least 1")
        config = (
            self.config
            if max_steps is None
            else replace(self.config, max_steps=max_steps)
        )
        if timeout is not None and not timedelta(0) < timeout <= MAX_RUN_TIMEOUT:
            raise ValueError("timeout must be positive and at most 7 days")
        timeout_s = None if timeout is None else math.ceil(timeout.total_seconds())
        navigator = self.navigator  # fails before a run row is created
        self.store.expire_stale_runs(self.config.run_timeout)
        run_id = self.store.create_run(
            device_id, goal, mask_variables(variables), timeout_s=timeout_s
        )
        return Run(
            run_id=run_id,
            device_id=device_id,
            goal=goal,
            variables=variables,
            config=config,
            store=self.store,
            navigator=navigator,
            entity_vars=entity_vars,
            resolvables=resolvables,
            generate=specs,
        )

    # ---- device profile (spec §5.10) ------------------------------------------------

    def update_device(self, device_id: str, info: DeviceInfo) -> None:
        """Merge `info` into the stored profile (None fields keep their value)."""
        self.store.upsert_device(device_id, info)

    def device(self, device_id: str) -> dict[str, Any] | None:
        """The stored profile of `device_id` (apps included), or None."""
        return self.store.get_device(device_id)

    # ---- graph navigation (no AI) ----------------------------------------------------

    def home_screen(self, package: str) -> int | None:
        """Informational (the web tree's root): a screen the AI flagged as the
        app's main screen (most hits, then lowest id), else the target of its most
        frequent launch_app transition, else its first screen. None if the app is
        unknown. `navigate_home` does not use it (home = cold start)."""
        screens, transitions = self.store.app_graph(package)
        instance = self.store.goal_side_effect_steps(package).instance_screens
        return default_root(screens, transitions, instance)

    def find_screens(self, package: str, query: str = "") -> list[ScreenRecord]:
        """Screens of the app whose name or description contains `query` (any case)."""
        screens, _ = self.store.app_graph(package)
        needle = query.casefold()
        return [
            s
            for s in screens
            if needle in s.name.casefold() or needle in s.description.casefold()
        ]

    def navigate_home(
        self,
        device_id: str,
        package: str,
        variables: Mapping[str, VariableValue] | None = None,
    ) -> NavigationRun:
        """Go to the app's home, without any AI call: home = cold start. The
        first action is ONE cold `launch_app` (force-stop + start: resets the
        app's state, e.g. a draft); known startup popups are then dismissed by
        their global recipes, and any other screen of the app (known or not)
        ends it `done`. No known screen of the app is needed."""
        values = dict(variables or {})
        self.store.expire_stale_runs(self.config.run_timeout)
        run_id = self.store.create_run(
            device_id, home_goal(package), mask_variables(values)
        )
        return NavigationRun(
            run_id=run_id,
            device_id=device_id,
            target=None,
            variables=values,
            config=self.config,
            store=self.store,
            home_package=package,
        )

    def navigate(
        self,
        device_id: str,
        target_screen_id: int,
        variables: Mapping[str, VariableValue] | None = None,
    ) -> NavigationRun:
        """Drive to a known screen along recorded transitions, without any AI call."""
        target = self.store.get_screen(target_screen_id)
        if target is None:
            raise ValueError(f"unknown screen {target_screen_id}")
        values = dict(variables or {})
        self.store.expire_stale_runs(self.config.run_timeout)
        run_id = self.store.create_run(
            device_id, navigation_goal(target.id), mask_variables(values)
        )
        return NavigationRun(
            run_id=run_id,
            device_id=device_id,
            target=target,
            variables=values,
            config=self.config,
            store=self.store,
        )
