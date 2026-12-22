"""Variables Atlas creates itself (task 21), mixin of `Run`.

The caller lists the names it lets Atlas create (`start_run(generate=...)`):
- "text" (a username...): written by the AI in its answer's `generated` field;
  missing when a step needs it, one more AI call with hint "generate NAME";
- "password" / "code": drawn locally with `secrets`, wrapped as `Secret` (masked
  everywhere, never sent to the AI).

A value is a normal run variable once created (stored masked like any other). A
new need of an already created name ("username taken") replaces it, at most
MAX_REGENERATIONS times per name; then the caller is asked (need_variable)."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from adb_atlas.ai.schema import (
    Navigator,
    NavigatorError,
    NavigatorResponse,
    generated_error,
)
from adb_atlas.contract import (
    Action,
    GenerateSpec,
    MissingVariable,
    Secret,
    VariableValue,
)
from adb_atlas.engine import serve
from adb_atlas.engine.state import ObsContext, Recipe
from adb_atlas.generate import (
    MAX_REGENERATIONS,
    generate_code,
    generate_password,
    generated_length,
)
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.templates import placeholders

VARIABLES_ADDED_HINT = "variables added"


def generate_hint(name: str) -> str:
    return f"generate {name}"


class Generation:
    """Mixin of `Run`: creating, replacing and exposing generated variables."""

    id: str
    _store: AtlasStore
    _nav: Navigator
    _steps: int
    _variables: dict[str, VariableValue]
    _recipe: Recipe | None
    _suspended: Recipe | None
    _generate_specs: dict[str, GenerateSpec]
    # created values by name (a copy is exposed as `run.generated`)
    _generated: dict[str, VariableValue]
    _regenerations: dict[str, int]
    # names asked to the AI with hint "generate NAME" and not obtained since
    _gen_asked: set[str]
    # text names whose value the latest AI answer created or replaced
    _just_generated: set[str]
    # every value created per name, in order (the current one last)
    _generated_history: dict[str, list[VariableValue]]
    # Secret values replaced in this run (regenerated, provided over): still
    # masked everywhere, the screen may keep showing them
    _retired_secrets: list[Secret]
    # password/code name → screen ident where it was first typed
    _typed_on: dict[str, str]

    if TYPE_CHECKING:

        def _request(
            self,
            ctx: ObsContext,
            hint: str | None,
            apps: tuple[list[str] | None, int],
            answer: dict[str, Any] | None,
        ) -> Any: ...

        def _forget_adjusted(self, names: set[str]) -> None: ...
        def _apps_for_ai(self) -> tuple[list[str] | None, int]: ...
        def _log_ai_call(self, *args: Any) -> None: ...
        def _ask(
            self, ctx: ObsContext, hint: str | None, *, serve_only: bool = False
        ) -> Action: ...

    @property
    def generated(self) -> dict[str, VariableValue]:
        """Variables Atlas created in this run (Secret for password/code)."""
        return dict(self._generated)

    @property
    def generated_history(self) -> dict[str, list[VariableValue]]:
        """Every value Atlas created per name, oldest first (current one last;
        Secret for password/code): an earlier one may already be in use."""
        return {name: list(values) for name, values in self._generated_history.items()}

    @property
    def retired_secrets(self) -> tuple[Secret, ...]:
        """Secret values replaced during the run, still masked everywhere."""
        return tuple(self._retired_secrets)

    # ---- masking -----------------------------------------------------------------------

    def _masking(self) -> dict[str, VariableValue]:
        """What every redactor masks: the run's variables plus the Secrets they
        no longer hold (a regenerated password may still show on screen)."""
        if not self._retired_secrets:
            return self._variables
        out: dict[str, VariableValue] = {
            f" retired{i}": value for i, value in enumerate(self._retired_secrets)
        }
        out.update(self._variables)
        return out

    def _retire(self, name: str, new: VariableValue | None = None) -> None:
        """Before `name` is overwritten: keep its Secret value masked."""
        old = self._variables.get(name)
        if (
            isinstance(old, Secret)
            and old is not new
            and all(old is not kept for kept in self._retired_secrets)
        ):
            self._retired_secrets.append(old)

    # ---- creating ----------------------------------------------------------------------

    def _generatable(self, name: str) -> GenerateSpec | None:
        """The spec of `name` if Atlas may still create it (cap not reached)."""
        spec = self._generate_specs.get(name)
        if spec is None or self._regenerations.get(name, 0) >= MAX_REGENERATIONS:
            return None
        return spec

    def _set_generated(self, name: str, value: VariableValue) -> None:
        """Store a created value (replacing counts as a regeneration)."""
        if name in self._generated:
            self._regenerations[name] = self._regenerations.get(name, 0) + 1
        # set with the old value, or its wording given before there was any value
        self._forget_adjusted({name})
        self._retire(name, value)
        self._generated[name] = value
        self._generated_history.setdefault(name, []).append(value)
        self._variables[name] = value
        self._gen_asked.discard(name)
        self._store.update_run_variables(self.id, serve.mask_variables(self._variables))

    def _generate_local(self, name: str) -> bool:
        """A password/code drawn locally (a new one if it exists). False when
        the name is not generatable locally (or its cap is reached)."""
        spec = self._generatable(name)
        if spec is None or spec.kind == "text":
            return False
        size = generated_length(spec)
        raw = (
            generate_password(size) if spec.kind == "password" else generate_code(size)
        )
        self._set_generated(name, Secret(raw))
        return True

    def _accept_generated(self, resp: NavigatorResponse) -> None:
        """Text values of a valid AI answer. A missing one is created; an
        existing one is replaced only when asked for (the answer refuses it
        with need_variable, or Atlas asked "generate NAME") and below the cap;
        otherwise the in-use value is kept. A value the caller provided itself
        is never overwritten."""
        self._just_generated = set()
        refused = {
            a.missing.name
            for a in resp.actions
            if a.type == "need_variable" and a.missing is not None
        }
        for name, value in resp.generated.items():
            spec = self._generate_specs.get(name)
            if spec is None or spec.kind != "text":
                continue  # refused by generated_error already
            current = self._generated.get(name)
            if current == value:
                continue
            if current is None:
                if name in self._variables:
                    continue  # given by the caller
            elif name not in refused and name not in self._gen_asked:
                continue  # unsolicited: the in-use value stays
            elif self._regenerations.get(name, 0) >= MAX_REGENERATIONS:
                continue  # cap reached: the in-use value stays
            self._set_generated(name, value)
            self._just_generated.add(name)

    def _note_typed(self, ctx: ObsContext, template: str | None) -> None:
        """A type_text served: where each password/code was first typed."""
        for name in placeholders(template or ""):
            spec = self._generate_specs.get(name)
            if spec is not None and spec.secret and name in self._generated:
                self._typed_on.setdefault(name, ctx.ident)

    def _ensure_generated(self, ctx: ObsContext, names: set[str]) -> None:
        """Create the missing generatable variables a step needs: password/code
        locally, text with one AI call (hint "generate NAME"). What cannot be
        created stays missing: the step then asks the caller as usual."""
        for name in sorted(names - self._variables.keys()):
            spec = self._generatable(name)
            if spec is None:
                continue
            if spec.kind == "text":
                self._ask_generated(ctx, name)
            else:
                self._generate_local(name)

    def _ask_generated(self, ctx: ObsContext, name: str) -> bool:
        """One AI call (and one retry if its `generated` is invalid) whose only
        use is the value of `name`; its actions are ignored (a replayed recipe
        goes on). At most once until a value is obtained."""
        if name in self._gen_asked:
            return False
        self._gen_asked.add(name)
        hint = generate_hint(name)
        specs = list(self._generate_specs.values())
        apps = self._apps_for_ai()
        for _ in range(2):
            req = self._request(ctx, hint, apps, None)
            step_idx, started = self._steps, time.monotonic()
            if hasattr(self._nav, "last_call"):  # never log a previous call's trace
                try:
                    self._nav.last_call = None  # type: ignore[attr-defined]
                except AttributeError:
                    pass
            try:
                resp = self._nav.decide(req)
            except NavigatorError as exc:
                self._log_ai_call(req, None, "error", str(exc), step_idx, started)
                return False
            error = generated_error(resp, specs)
            if error is not None:
                self._log_ai_call(req, resp, "invalid", error, step_idx, started)
                hint = serve.join_hints(generate_hint(name), error)
                continue
            self._log_ai_call(req, resp, "ok", None, step_idx, started)
            self._accept_generated(resp)
            return name in self._variables
        return False

    # ---- needs -------------------------------------------------------------------------

    def _generatable_need(
        self, ctx: ObsContext, missing: MissingVariable | None
    ) -> Action | None:
        """A need_variable step for a generatable name: create (or replace) the
        value and ask the AI again with it, instead of asking the caller. None:
        not generatable (or cap reached, or the AI could not give a text value):
        the caller is asked."""
        if missing is None:
            return None
        name = missing.name
        spec = self._generatable(name)
        if spec is None:
            return None
        if name in self._variables and name not in self._generated:
            return None  # the caller's own value: only the caller replaces it
        typed = self._typed_on.get(name)
        if spec.secret and typed is not None and typed != ctx.ident:
            # typed elsewhere already (the real password?): never replaced here
            return None
        if spec.kind == "text":
            if name in self._just_generated:  # this very answer replaced it
                self._just_generated.discard(name)
                return self._ask_again(ctx, VARIABLES_ADDED_HINT)
            if name in self._gen_asked:
                return None
            self._gen_asked.add(name)
            return self._ask_again(ctx, generate_hint(name))
        if not self._generate_local(name):
            return None
        return self._ask_again(ctx, VARIABLES_ADDED_HINT)

    def _ask_again(self, ctx: ObsContext, hint: str) -> Action:
        """As after provide(): the current recipe lacked these variables."""
        self._recipe = None
        self._suspended = None
        return self._ask(ctx, hint)
