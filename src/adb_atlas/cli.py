"""Command line: run a goal on a phone, serve the web UI, manage the database."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Annotated, Any

import click
import typer
from pydantic import ValidationError

from adb_atlas.atlas import Atlas, AtlasConfig
from adb_atlas.contract import (
    Action,
    File,
    MissingVariable,
    Observation,
    ResolvableSpec,
    Secret,
    VariableValue,
    merge_resolvable,
    printable,
)
from adb_atlas.engine.run import RunFinishedError
from adb_atlas.knowledge.store import upgrade

app = typer.Typer(
    help="ADB Atlas: navigation brain for ADB-driven automation.",
    no_args_is_help=True,
)
db_app = typer.Typer(help="Database management.", no_args_is_help=True)
app.add_typer(db_app, name="db")

_sleep = time.sleep
_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")


def make_atlas(max_steps: int | None = None) -> Atlas:
    config = AtlasConfig.from_env()
    if max_steps is not None:
        config.max_steps = max_steps
    return Atlas(config)


def make_driver(serial: str) -> Any:
    from adb_atlas.drivers.adb import AdbDriver

    return AdbDriver(serial, sleep=_sleep)


def _split(raw: str, option: str) -> tuple[str, str]:
    key, sep, value = raw.partition("=")
    if not sep or not key:
        raise typer.BadParameter(f"{raw!r}: expected k=v", param_hint=option)
    return key, value


def parse_vars(variables: list[str], secrets: list[str]) -> dict[str, VariableValue]:
    out: dict[str, VariableValue] = {}
    for raw in variables:
        key, value = _split(raw, "--var")
        if value.startswith("@@"):
            out[key] = value[1:]  # "@@bob" is the literal "@bob"
        elif value.startswith("@"):
            path = value[1:]
            if not Path(path).is_file():
                raise typer.BadParameter(f"file not found: {path}", param_hint="--var")
            out[key] = File(path=path)
        else:
            out[key] = value
    for raw in secrets:
        key, value = _split(raw, "--secret")
        out[key] = Secret(value)
    return out


def parse_resolvables(raw: list[str]) -> list[ResolvableSpec]:
    """`name:kind[:description]` (the description may itself contain ':')."""
    out: list[ResolvableSpec] = []
    for item in raw:
        name, sep, rest = item.partition(":")
        kind, _, description = rest.partition(":")
        if not sep or not name or not kind:
            raise typer.BadParameter(
                f"{item!r}: expected name:kind[:description]",
                param_hint="--resolvable",
            )
        try:
            out.append(
                ResolvableSpec(name=name, kind=kind, description=description.strip())
            )
        except ValidationError as exc:
            reason = exc.errors()[0]["msg"]
            raise typer.BadParameter(
                f"{item!r}: {reason}", param_hint="--resolvable"
            ) from None
    return out


def _redact(text: str, variables: dict[str, VariableValue]) -> str:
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
        text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", "***", text)
    return text


def _describe(action: Action) -> str:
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


@app.command()
def run(
    device: Annotated[str, typer.Option(help="ADB serial")],
    goal: Annotated[str, typer.Option(help="Goal, may use {variables}")],
    var: Annotated[
        list[str] | None,
        typer.Option(
            "--var",
            help="k=v; k=@/path sends a file; start a value with @@ for a literal @",
        ),
    ] = None,
    secret: Annotated[
        list[str] | None, typer.Option("--secret", help="k=v, never logged")
    ] = None,
    max_steps: Annotated[
        int | None, typer.Option("--max-steps", help="Step limit (engine default)")
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            help="Include error messages and one line per AI call (secrets masked)",
        ),
    ] = False,
    app_package: Annotated[
        str | None, typer.Option("--app", help="Package to launch first")
    ] = None,
    entity: Annotated[
        list[str] | None,
        typer.Option(
            "--entity",
            help="Variable identifying an entity (contact, user, profile...); "
            "repeatable",
        ),
    ] = None,
    resolvable: Annotated[
        list[str] | None,
        typer.Option(
            "--resolvable",
            help="name:kind[:description] of an input you can give on request "
            "(kind: text, otp_email, otp_sms, password, choice, file); repeatable",
        ),
    ] = None,
    ask: Annotated[
        bool,
        typer.Option(
            "--ask",
            help="On a missing variable, prompt for it here (secrets hidden) "
            "instead of stopping with exit code 2",
        ),
    ] = False,
) -> None:
    """Drive the phone until Atlas says the goal is reached."""
    variables = parse_vars(var or [], secret or [])
    resolvables = parse_resolvables(resolvable or [])
    atlas = make_atlas(max_steps)
    driver = make_driver(device)
    try:
        run_ = atlas.start_run(
            device,
            goal,
            variables,
            entity_vars=entity or [],
            resolvables=resolvables,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    launch = (  # cold: learning starts from the app's real main screen (task 18)
        Action(type="launch_app", package=app_package, cold=True, source="atlas")
        if app_package
        else None
    )
    code = _drive(
        run_, driver, variables, verbose, launch, ask=ask, resolvables=resolvables
    )
    if code:
        raise typer.Exit(code)


def _ask_value(missing: MissingVariable) -> VariableValue | None:
    """Prompt for a missing variable; None if the user gave nothing (EOF, Ctrl-D).
    A secret is read hidden and never echoed; AI-written labels are shown without
    control characters."""
    options = missing.options if missing.kind == "choice" else None
    for i, option in enumerate(options or [], 1):
        typer.echo(f"  {i}) {printable(option)}")
    label = f"{missing.name} ({missing.kind})"
    if missing.description:
        label += f" — {printable(missing.description)}"
    try:
        raw: str = typer.prompt(label, hide_input=missing.secret)
    except (typer.Abort, click.exceptions.Abort):  # EOF / Ctrl-D
        return None
    if options:
        raw = _pick(raw, options)
    if missing.secret:
        return Secret(raw)
    if missing.kind == "file":
        if not Path(raw).is_file():
            typer.echo(f"file not found: {printable(raw)}", err=True)
            return None
        return File(path=raw)
    return raw


def _pick(raw: str, options: list[str]) -> str:
    """A numbered choice ("2") → its option; anything else is kept as typed."""
    text = raw.strip()
    if not text.isdecimal():
        return raw
    try:
        number = int(text)
    except ValueError:
        return raw
    return options[number - 1] if 1 <= number <= len(options) else raw


def _drive(
    run_: Any,
    driver: Any,
    variables: dict[str, VariableValue],
    verbose: bool,
    launch: Action | None = None,
    *,
    ask: bool = False,
    resolvables: list[ResolvableSpec] | None = None,
) -> int:
    """Observe → next_step → execute until done/failed; returns the exit code.

    Shared by `run` and `navigate`; the run never stays "running".
    """
    code = 0
    first = True
    try:
        if launch is not None:
            driver.execute(launch)
        while True:
            obs = driver.observe()
            if first:  # device profile once per run; later via `query device_info`
                first = False
                obs = _with_device_info(obs, driver)
            action = run_.next_step(obs)
            if verbose:  # one line per AI call (already masked; masked again)
                for line in getattr(run_, "pop_ai_calls", list)():
                    typer.echo(_redact(line, variables))
            typer.echo(_redact(_describe(action), variables))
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
                value = _ask_value(missing) if ask and missing is not None else None
                if value is not None:
                    assert missing is not None
                    variables[missing.name] = value  # redacted from now on
                    run_.provide({missing.name: value})
                    continue
                name = missing.name if missing else "?"
                desc = missing.description if missing else ""
                line = f"missing variable: {name} {printable(desc)}".rstrip()
                typer.echo(line, err=True)
                run_.finish("aborted")
                code = 2
                break
            run_.report(driver.execute(action))  # a wait sleeps inside execute
    except KeyboardInterrupt:
        typer.echo("aborted")
        code = 130
    except Exception as e:  # noqa: BLE001  # keep the run from staying "running"
        detail = f": {_redact(str(e), variables)}" if verbose else ""
        typer.echo(f"error: {type(e).__name__}{detail}", err=True)
        code = 1
        _finish_quietly(run_, "failed")  # a crash, not a user abort
    finally:
        _finish_quietly(run_, "aborted")  # Ctrl-C (no-op if already finished)
    return code


def _finish_quietly(run_: Any, status: str) -> None:
    """finish(status), ignoring a run that already ended (in another status)."""
    try:
        run_.finish(status)
    except RunFinishedError:
        pass


def _with_device_info(obs: Any, driver: Any) -> Any:
    """The observation with the driver's device profile (best effort)."""
    get_info = getattr(driver, "device_info", None)
    if get_info is None or not isinstance(obs, Observation):
        return obs
    try:
        return obs.model_copy(update={"device_info": get_info()})
    except Exception:  # noqa: BLE001  # the profile is optional: never block a run
        return obs


@app.command()
def navigate(
    device: Annotated[str, typer.Option(help="ADB serial")],
    to: Annotated[
        int | None, typer.Option("--to", help="Target screen id (see the web UI)")
    ] = None,
    home: Annotated[
        bool,
        typer.Option(
            "--home",
            help="Go to the app's home screen (needs --app); may force-stop and "
            "restart the app once when no safe path is known",
        ),
    ] = False,
    app_package: Annotated[
        str | None, typer.Option("--app", help="Package whose home --home targets")
    ] = None,
    max_steps: Annotated[
        int | None, typer.Option("--max-steps", help="Step limit (engine default)")
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", help="Include error messages"),
    ] = False,
) -> None:
    """Go to a known screen along recorded transitions, without any AI call."""
    if (to is None) == (not home):
        raise typer.BadParameter("give exactly one of --to or --home")
    if home and not app_package:
        raise typer.BadParameter("--home needs --app", param_hint="--app")
    if to is not None and app_package:
        raise typer.BadParameter("--app only goes with --home", param_hint="--app")
    atlas = make_atlas(max_steps)
    try:
        if to is not None:
            run_ = atlas.navigate(device, to)
        else:  # may cold-launch the app once (resets its state)
            run_ = atlas.navigate_home(device, app_package or "")
    except ValueError as e:  # unknown screen id / app without any known screen
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None
    code = _drive(run_, make_driver(device), {}, verbose)
    if code:
        raise typer.Exit(code)


@app.command()
def screens(
    app_package: Annotated[str, typer.Option("--app", help="Package to list")],
    set_home: Annotated[
        int | None,
        typer.Option("--set-home", help="Flag this screen id as the app's home"),
    ] = None,
    unset_home: Annotated[
        int | None,
        typer.Option("--unset-home", help="Clear a wrong home flag on this screen id"),
    ] = None,
) -> None:
    """List the app's known screens (id, name, 🏠 home, obstacle); fix home flags."""
    atlas = make_atlas()
    store = atlas.store
    rows, _ = store.app_graph(app_package)
    if not rows:
        typer.echo(f"no known screen for {app_package}", err=True)
        raise typer.Exit(1)
    ids = {s.id for s in rows}
    for screen_id, flag in ((set_home, True), (unset_home, False)):
        if screen_id is None:
            continue
        if screen_id not in ids:
            typer.echo(f"screen {screen_id} is not a screen of {app_package}", err=True)
            raise typer.Exit(1)
        store.set_screen_home(screen_id, flag)
    if set_home is not None or unset_home is not None:
        rows, _ = store.app_graph(app_package)
    instance = store.goal_side_effect_steps(app_package).instance_screens
    for s in rows:
        flags = []
        if s.is_home:
            flags.append("🏠 (ignored: instance screen)" if s.id in instance else "🏠")
        if s.is_obstacle:
            flags.append("obstacle")
        typer.echo(f"{s.id}\t{printable(s.name)}\t{' '.join(flags)}".rstrip())


@app.command()
def web(
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option()] = 8765,
) -> None:
    """Serve the live web UI (read-only view of the atlas)."""
    import uvicorn

    from adb_atlas.knowledge.store import AtlasStore
    from adb_atlas.web.app import create_app

    url = os.environ.get("ATLAS_DB_URL")
    if not url:
        typer.echo("ATLAS_DB_URL is not set", err=True)
        raise typer.Exit(1)
    if host not in ("127.0.0.1", "localhost", "::1"):
        typer.echo(
            f"warning: {host} is not loopback; the UI has no authentication "
            "and shows goals, screens and masked variables to anyone who can reach it",
            err=True,
        )
    uvicorn.run(create_app(AtlasStore(url)), host=host, port=port)


@app.command()
def devices() -> None:
    """List the stored device profiles."""
    rows = make_atlas().store.list_devices()
    if not rows:
        typer.echo("no device stored yet")
        return
    for d in rows:
        count = "?" if d["app_count"] is None else str(d["app_count"])
        typer.echo(
            f"{d['device_id']}\t{d['model'] or '?'}\t"
            f"Android {d['android_version'] or '?'}\t{count} apps\t"
            f"updated {d['updated_at']}"
        )


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Apply migrations (alembic upgrade head) on ATLAS_DB_URL."""
    url = os.environ.get("ATLAS_DB_URL")
    if not url:
        typer.echo("ATLAS_DB_URL is not set", err=True)
        raise typer.Exit(1)
    upgrade(url)
    typer.echo("database up to date")


@app.command("record-fixture")
def record_fixture(
    device: Annotated[str, typer.Option(help="ADB serial")],
    name: Annotated[str, typer.Option(help="Fixture name")],
    out: Annotated[Path, typer.Option(help="Fixtures root")] = Path("tests/fixtures"),
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite existing files")
    ] = False,
) -> None:
    """Save the current screen as dumps/NAME.xml and screens/NAME.png."""
    if not _NAME.match(name):
        raise typer.BadParameter("use letters, digits, _ . - only", param_hint="--name")
    xml_path = out / "dumps" / f"{name}.xml"
    png_path = out / "screens" / f"{name}.png"
    existing = [p for p in (xml_path, png_path) if p.exists()]
    if existing and not force:
        typer.echo(f"{existing[0]} exists; use --force to overwrite", err=True)
        raise typer.Exit(1)
    obs = make_driver(device).observe()
    xml_path.parent.mkdir(parents=True, exist_ok=True)
    png_path.parent.mkdir(parents=True, exist_ok=True)
    xml_path.write_text(obs.ui_dump, encoding="utf-8")
    if obs.screenshot:
        png_path.write_bytes(obs.screenshot)
    typer.echo(f"wrote {xml_path} and {png_path}")
