"""One run at a time in a background thread, pausing on need_variable."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from adb_atlas.contract import (
    Action,
    File,
    GenerateSpec,
    MissingVariable,
    Secret,
    VariableValue,
)
from adb_atlas.drive import drive

MAX_LOG = 500


class BusyError(RuntimeError):
    """A run is already in progress on this console."""


class NoNeedError(RuntimeError):
    """No variable is being asked for (or not that one)."""


class Console:
    """Drives one run at a time on `device`. The Atlas and the driver are built
    on the first start (never at construction: no phone, no DB until needed)."""

    def __init__(
        self,
        device: str,
        atlas_factory: Callable[[], Any],
        driver_factory: Callable[[], Any],
    ) -> None:
        self.device = device
        self._atlas_factory = atlas_factory
        self._driver_factory = driver_factory
        self._atlas: Any = None
        self._driver: Any = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._run: Any = None
        self._variables: dict[str, VariableValue] = {}
        self._need: MissingVariable | None = None
        self._answer: dict[str, VariableValue] | None = None
        self._answered = threading.Event()
        self._stop = threading.Event()
        self._log: deque[dict[str, Any]] = deque(maxlen=MAX_LOG)
        self._code: int | None = None

    # ---- control ---------------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def need(self) -> MissingVariable | None:
        return self._need

    @property
    def atlas(self) -> Any:
        if self._atlas is None:
            self._atlas = self._atlas_factory()
        return self._atlas

    def start(
        self,
        goal: str,
        variables: Mapping[str, VariableValue],
        *,
        app_package: str | None = None,
        entity_vars: Sequence[str] = (),
        generate: Sequence[GenerateSpec] = (),
        max_steps: int | None = None,
    ) -> str:
        """Start a run (BusyError if one is running; ValueError if invalid).
        `max_steps`: this run's step limit; `generate`: variables Atlas may
        create (task 21)."""
        with self._lock:
            if self.busy:
                raise BusyError("a run is already in progress")
            atlas = self.atlas
            variables = dict(variables)
            run_ = atlas.start_run(
                self.device,
                goal,
                variables,
                entity_vars=list(entity_vars),
                generate=list(generate),
                max_steps=max_steps,
            )
            try:
                if self._driver is None:
                    self._driver = self._driver_factory()
            except BaseException:
                run_.finish("failed")
                raise
            launch = (  # cold, like `atlas run --app`
                Action(
                    type="launch_app", package=app_package, cold=True, source="atlas"
                )
                if app_package
                else None
            )
            self._run, self._variables = run_, variables
            self._need, self._answer, self._code = None, None, None
            self._stop.clear()
            self._answered.clear()
            self._log.clear()
            self._thread = threading.Thread(
                target=self._work,
                args=(run_, self._driver, variables, launch),
                name="atlas-console-run",
                daemon=True,
            )
            self._thread.start()
            return str(run_.id)

    def provide(self, name: str, raw: str, secret: bool = False) -> None:
        """Answer the pending need (NoNeedError if none / another name)."""
        with self._lock:
            need = self._need
            if need is None or need.name != name:
                raise NoNeedError("no such variable is being asked for")
            value: VariableValue
            if need.secret or secret:
                value = Secret(raw)
            elif need.kind == "file":
                if not Path(raw).is_file():
                    raise ValueError("file not found")
                value = File(path=raw)
            else:
                value = raw
            self._answer = {name: value}
            self._need = None
            self._answered.set()

    def reveal(self, name: str) -> str:
        """A generated variable of the current (or last) run, in clear: what the
        page shows on demand only (KeyError if there is none of that name)."""
        with self._lock:
            run_ = self._run
            generated = getattr(run_, "generated", None) or {}
        value = generated[name]  # KeyError
        if isinstance(value, Secret):
            return value.reveal()
        if isinstance(value, File):
            return value.path
        return str(value)

    def stop(self) -> bool:
        """Abort the current run (also while it waits for a variable): the worker
        calls finish("aborted") and exits. Returns whether a run was going."""
        with self._lock:
            self._stop.set()
            self._answered.set()
            return self.busy

    def wait_idle(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    # ---- worker ----------------------------------------------------------------------

    def _work(
        self,
        run_: Any,
        driver: Any,
        variables: dict[str, VariableValue],
        launch: Action | None,
    ) -> None:
        code = 1
        try:
            code = drive(
                run_,
                driver,
                variables,
                verbose=False,  # no exception details in the page
                launch=launch,
                on_need=self._on_need,
                echo=self._echo,
                should_stop=self._stop.is_set,
            )
        finally:
            with self._lock:
                self._code = code
                self._need = None

    def _echo(self, line: str, err: bool = False) -> None:
        self._log.append({"text": line, "err": err})

    def _on_need(self, missing: MissingVariable) -> dict[str, VariableValue] | None:
        with self._lock:
            if self._stop.is_set():
                return None
            self._need, self._answer = missing, None
            self._answered.clear()
        self._answered.wait()
        with self._lock:
            self._need = None
            return None if self._stop.is_set() else self._answer

    # ---- view ------------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """What the page shows, without any store read (no secret value in it)."""
        with self._lock:
            need = self._need
            run_ = self._run
            return {
                "device": self.device,
                "busy": self.busy,
                "run_id": None if run_ is None else str(run_.id),
                "status": None if run_ is None else str(run_.status),
                "exit_code": self._code,
                "need": None
                if need is None
                else {
                    "name": need.name,
                    "kind": need.kind,
                    "description": need.description,
                    "secret": need.secret,
                    "options": need.options if need.kind == "choice" else None,
                },
                "log": list(self._log),
                # task 21: names Atlas created; secret values never in here
                "generated": [
                    {
                        "name": name,
                        "secret": isinstance(value, Secret),
                        "value": value if isinstance(value, str) else None,
                    }
                    for name, value in (getattr(run_, "generated", None) or {}).items()
                ],
            }
