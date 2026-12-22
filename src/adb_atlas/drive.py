"""The drive loop shared by the CLI (`run`, `navigate`) and the console.

observe → next_step → execute → report until done/failed; every printed line has
the run's Secret values masked, and the run never stays "running"."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Mapping
from typing import Any

from adb_atlas.contract import (
    Action,
    MissingVariable,
    Observation,
    ResolvableSpec,
    Secret,
    VariableValue,
    merge_resolvable,
    printable,
)
from adb_atlas.engine.run import RunFinishedError
from adb_atlas.engine.serve import secret_pattern

# echo(line, err): err=True for the lines the CLI writes to stderr
Echo = Callable[..., None]
# on_need(missing) → the variables to provide, or None to abort the run
OnNeed = Callable[[MissingVariable], Mapping[str, VariableValue] | None]


class _Stopped(Exception):
    """should_stop() said so: the run ends "aborted" (code 130)."""


def redact(text: str, variables: Mapping[str, VariableValue]) -> str:
    """Mask every Secret value (whole token) of the run."""
    values = sorted(
        {
            v.reveal()
            for v in variables.values()
            if isinstance(v, Secret) and v.reveal()
        },
        key=len,
        reverse=True,
    )
    for value in values:
        text = re.sub(rf"(?<!\w){secret_pattern(value)}(?!\w)", "***", text)
    return text


def masking(run_: Any, variables: Mapping[str, VariableValue]) -> dict[str, Any]:
    """The variables to mask lines with: the caller's, the ones Atlas created
    in the run and every earlier value of them, and the run's replaced Secrets
    (task 21: a regenerated password may still show on screen)."""
    out: dict[str, Any] = {}
    retired = getattr(run_, "retired_secrets", None) or ()
    history = getattr(run_, "generated_history", None)
    earlier = [
        value
        for values in (history.values() if isinstance(history, Mapping) else ())
        for value in values
    ]
    for i, value in enumerate([*retired, *earlier]):
        out[f" masked{i}"] = value
    generated = getattr(run_, "generated", None)
    if isinstance(generated, Mapping):
        out.update(generated)
    out.update(variables)
    return out


def describe(action: Action) -> str:
    """One line; never prints typed text (it may be a secret)."""
    target = ""
    if action.target is not None:
        sel = action.target.selector
        if sel is not None:
            target = (
                sel.resource_id or sel.text or sel.content_desc or sel.class_name or ""
            )
        if not target and action.target.bounds:
            target = str(action.target.bounds)
    extra = action.package or action.direction or action.file_path or action.query or ""
    if action.type == "launch_app" and action.cold:
        extra = f"{extra} (cold)"
    return f"[{action.source}] {action.type} {target or extra} {action.reason}".rstrip()


def finish_quietly(run_: Any, status: str, **options: bool) -> None:
    """finish(status), ignoring a run that already ended (in another status)."""
    try:
        run_.finish(status, **options)
    except RunFinishedError:
        pass


def with_device_info(obs: Any, driver: Any) -> Any:
    """The observation with the driver's device profile (best effort)."""
    get_info = getattr(driver, "device_info", None)
    if get_info is None or not isinstance(obs, Observation):
        return obs
    try:
        return obs.model_copy(update={"device_info": get_info()})
    except Exception:  # noqa: BLE001  # the profile is optional: never block a run
        return obs


def _print(line: str, err: bool = False) -> None:
    print(line, file=sys.stderr if err else sys.stdout)


def drive(
    run_: Any,
    driver: Any,
    variables: dict[str, VariableValue],
    *,
    verbose: bool = False,
    launch: Action | None = None,
    on_need: OnNeed | None = None,
    resolvables: list[ResolvableSpec] | None = None,
    echo: Echo = _print,
    should_stop: Callable[[], bool] | None = None,
) -> int:
    """Drive `run_` on `driver` until done/failed; returns the exit code
    (0 done, 1 failed or crashed, 2 missing variable, 130 stopped).

    `on_need` is asked for each need_variable (with the declared resolvable's
    secrecy applied); the variables it returns are added to `variables` (so they
    are masked from then on) and provided to the run. `should_stop` is checked
    before every observation: True aborts the run."""
    code = 0
    first = True
    try:
        if launch is not None:
            outcome = driver.execute(launch)
            if outcome is not None and not outcome.ok:  # wrong package, app removed
                error = redact(
                    outcome.error or "unknown error", masking(run_, variables)
                )
                echo(f"cannot launch {launch.package}: {error}", err=True)
                run_.finish("failed")
                return 1
        while True:
            if should_stop is not None and should_stop():
                raise _Stopped
            obs = driver.observe()
            if first:  # device profile once per run; later via `query device_info`
                first = False
                obs = with_device_info(obs, driver)
            action = run_.next_step(obs)
            masked = masking(run_, variables)
            if verbose:  # one line per AI call (already masked; masked again)
                for line in getattr(run_, "pop_ai_calls", list)():
                    echo(redact(line, masked))
            echo(redact(describe(action), masked))
            if action.type == "done":
                run_.finish("done")
                break
            if action.type == "failed":
                run_.finish("failed")
                code = 1
                break
            if action.type == "need_variable":
                missing = action.missing
                if missing is not None:  # the declared secrecy wins (task 17)
                    declared = {r.name: r for r in resolvables or []}
                    missing = merge_resolvable(missing, declared.get(missing.name))
                given = (
                    on_need(missing)
                    if on_need is not None and missing is not None
                    else None
                )
                if given:
                    variables.update(given)  # redacted from now on
                    run_.provide(dict(given))
                    continue
                if should_stop is not None and should_stop():
                    raise _Stopped  # the user stopped during the pause
                name = missing.name if missing else "?"
                desc = missing.description if missing else ""
                line = f"missing variable: {name} {printable(desc)}".rstrip()
                echo(line, err=True)
                run_.finish("aborted")
                code = 2
                break
            run_.report(driver.execute(action))  # a wait sleeps inside execute
    except _Stopped:
        echo("stopped by user")
        code = 130
    except KeyboardInterrupt:
        echo("aborted")
        code = 130
    except Exception as e:  # noqa: BLE001  # keep the run from staying "running"
        detail = f": {redact(str(e), masking(run_, variables))}" if verbose else ""
        echo(f"error: {type(e).__name__}{detail}", err=True)
        code = 1
        finish_quietly(run_, "failed")  # a crash, not a user abort
    finally:
        # stopped by a person (no-op if already finished): nothing is confirmed, the
        # path may be the reason why they stopped
        finish_quietly(run_, "aborted", learn=False)
    return code
