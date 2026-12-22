"""Temporary run console: give a goal, inject variables when Atlas asks for them.

Separate from the read-only viewer (`atlas web`). Every POST needs the per-process
CSRF token and a same-origin Origin/Referer; every request needs the bound Host.
No secret value is ever sent back, but a variable Atlas generated (a password)
on an explicit POST /api/reveal (same CSRF/Origin checks, no-store)."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from adb_atlas.console.runner import BusyError, Console, NoNeedError
from adb_atlas.contract import GenerateSpec, Secret, VariableValue
from adb_atlas.web.app import _action

HERE = Path(__file__).parent
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


class VariableRow(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    value: str = Field(max_length=10_000)
    secret: bool = False


# a run started here without a step limit (the engine and CLI default is lower)
DEFAULT_MAX_STEPS = 100


class StartBody(BaseModel):
    goal: str = Field(max_length=2_000)
    app: str | None = Field(default=None, max_length=200)
    entity_vars: list[str] = Field(default_factory=list, max_length=50)
    variables: list[VariableRow] = Field(default_factory=list, max_length=100)
    max_steps: int | None = Field(default=None, ge=1, le=500)
    # variables Atlas may create: "name[:kind[:hint]]", comma-separated
    generate: str = Field(default="", max_length=2_000)


class RevealBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)


def parse_generate(raw: str) -> list[GenerateSpec]:
    """Comma-separated `name[:kind[:hint]]` (ValueError if one is invalid)."""
    return [GenerateSpec.parse(item) for item in raw.split(",") if item.strip()]


class ProvideBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    value: str = Field(max_length=10_000)
    secret: bool = False


def _hostport(host: str, port: int) -> str:
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # IPv6 literal
    return f"{host}:{port}"


def allowed_hosts(host: str, port: int) -> set[str]:
    """Host header values accepted: the bound host:port (any loopback name when
    bound to loopback). Anything else (DNS rebinding) is refused."""
    names = LOOPBACK if host in LOOPBACK else {host}
    return {_hostport(name, port) for name in names}


def _summary_step(s: dict[str, Any]) -> dict[str, Any]:
    return {
        "idx": s["idx"],
        "source": s["source"],
        "action": _action(s["action"]),
        "executed": s["executed"],
        "error": s["outcome_error"],
    }


def _summary_call(c: dict[str, Any]) -> dict[str, Any]:
    response = c.get("response") or {}
    return {
        "id": c["id"],
        "step_idx": c["step_idx"],
        "model": c["model"],
        "outcome": c["outcome"],
        "error": c["error"],
        "latency_ms": c["total_latency_ms"],
        "screen_name": response.get("screen_name"),
        "actions": [str(a.get("type")) for a in response.get("actions") or []],
        "goal_reached": bool(response.get("goal_reached")),
    }


SHUTDOWN_WAIT = 5.0


def shutdown(console: Console, timeout: float = SHUTDOWN_WAIT) -> None:
    """Server stopping (Ctrl-C): abort the run so it never stays "running"."""
    console.stop()
    console.wait_idle(timeout)


def _same_token(sent: str, token: str) -> bool:
    # bytes: compare_digest raises TypeError on a non-ASCII str
    return secrets.compare_digest(sent.encode("utf-8"), token.encode("utf-8"))


def create_app(
    console: Console,
    *,
    host: str = "127.0.0.1",
    port: int = 8766,
    web_url: str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        shutdown(console)

    app = FastAPI(
        title="ADB Atlas console",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    token = secrets.token_urlsafe(32)
    hosts = allowed_hosts(host, port)
    origins = {f"http://{h}" for h in hosts}

    def same_origin(request: Request) -> bool:
        origin = request.headers.get("origin")
        if origin is not None:
            return origin in origins
        referer = request.headers.get("referer")
        if referer is not None:
            return any(referer.startswith(o + "/") for o in origins)
        return False

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host") not in hosts:
            return JSONResponse({"detail": "forbidden host"}, status_code=403)
        if request.method not in SAFE_METHODS:
            sent = request.headers.get("x-csrf-token", "")
            if not same_origin(request) or not _same_token(sent, token):
                return JSONResponse({"detail": "forbidden"}, status_code=403)
        response: Response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        # never the default body: it echoes the input (a secret value maybe)
        fields = sorted(
            {".".join(str(p) for p in e.get("loc", ())[1:]) for e in exc.errors()}
        )
        return JSONResponse(
            {"detail": "invalid request", "fields": fields}, status_code=422
        )

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return templates.TemplateResponse(
            request,
            "console.html",
            {
                "csrf_token": token,
                "device": console.device,
                "web_url": web_url or "",
                "max_steps": DEFAULT_MAX_STEPS,
            },
        )

    @app.get("/api/state")
    def state():
        out = console.snapshot()
        out["variables"], out["steps"], out["ai_calls"] = {}, [], []
        run_id = out["run_id"]
        if run_id is not None:
            store = console.atlas.store
            row = next((r for r in store.recent_runs(200) if r["id"] == run_id), None)
            if row is not None:  # masked at storage
                out["variables"] = row["variables"] or {}
                out["status"] = row["status"]
            out["steps"] = [_summary_step(s) for s in store.run_steps(run_id)]
            out["ai_calls"] = [_summary_call(c) for c in store.ai_calls(run_id)]
        return out

    @app.post("/api/start")
    def start(body: StartBody):
        names = [v.name for v in body.variables]
        if len(names) != len(set(names)):
            raise HTTPException(400, "duplicate variable names")
        variables: dict[str, VariableValue] = {
            v.name: Secret(v.value) if v.secret else v.value for v in body.variables
        }
        entity = [e.strip() for e in body.entity_vars if e.strip()]
        try:
            run_id = console.start(
                body.goal,
                variables,
                app_package=(body.app or "").strip() or None,
                entity_vars=entity,
                generate=parse_generate(body.generate),
                max_steps=body.max_steps or DEFAULT_MAX_STEPS,
            )
        except BusyError:
            raise HTTPException(409, "a run is already in progress") from None
        except ValueError as exc:  # invalid goal/entity vars, missing config
            raise HTTPException(400, str(exc)) from None
        return {"run_id": run_id}

    @app.post("/api/provide")
    def provide(body: ProvideBody):
        try:
            console.provide(body.name, body.value, secret=body.secret)
        except NoNeedError:
            raise HTTPException(409, "no such variable is being asked for") from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"ok": True}

    @app.post("/api/reveal")
    def reveal(body: RevealBody):
        """A generated variable in clear (current or last run), on demand only."""
        try:
            value = console.reveal(body.name)
        except KeyError:
            raise HTTPException(404, "no such generated variable") from None
        return {"name": body.name, "value": value}

    @app.post("/api/stop")
    @app.post("/api/abort")
    def stop():
        return {"stopping": console.stop()}

    return app
