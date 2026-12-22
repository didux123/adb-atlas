"""Read-only live viewer of the shared atlas (server-rendered, no external assets)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sse_starlette import EventSourceResponse

from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.web.hosts import host_allowed
from adb_atlas.web.live import POLL_INTERVAL, event_stream
from adb_atlas.web.tree import build_tree

HERE = Path(__file__).parent


def _pretty(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _action(a: dict | None) -> str:
    """One-line summary of a stored (already masked) action."""
    if not a:
        return ""
    parts = [str(a.get("type", ""))]
    sel = ((a.get("target") or {}).get("selector")) or {}
    label = sel.get("resource_id") or sel.get("text") or sel.get("content_desc")
    if label:
        parts.append(str(label).rsplit("/", 1)[-1])
    for key in ("text", "package", "direction", "file_var", "query"):
        if a.get(key):
            parts.append(f"{key}={a[key]}")
    if a.get("reason"):
        parts.append(f"({a['reason']})")
    return " ".join(parts)


def _indent(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def timeline(
    steps: list[dict[str, Any]], calls: list[dict[str, Any]]
) -> list[tuple[str, dict[str, Any]]]:
    """Steps and AI calls in run order: each call just before the step it led to."""
    end = float("inf")

    def key(item: tuple[str, dict[str, Any]]) -> tuple[float, int, int]:
        kind, row = item
        idx = row["idx"] if kind == "step" else row["step_idx"]
        return (end if idx is None else idx, 0 if kind == "ai" else 1, row["id"])

    items = [("step", s) for s in steps] + [("ai", c) for c in calls]
    return sorted(items, key=key)


def create_app(
    store: AtlasStore,
    poll_interval: float = POLL_INTERVAL,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> FastAPI:
    """The viewer served at `host`:`port`; any other Host header is refused."""
    app = FastAPI(title="ADB Atlas", docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.filters["pretty"] = _pretty
    templates.env.filters["action"] = _action
    templates.env.filters["indent"] = _indent
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not host_allowed(request.headers.get("host"), host, port):
            return JSONResponse({"detail": "forbidden host"}, status_code=403)
        return await call_next(request)

    def page(request: Request, name: str, **ctx: object) -> HTMLResponse:
        return templates.TemplateResponse(request, name, ctx)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return page(
            request, "index.html", apps=store.list_apps(), runs=store.recent_runs(10)
        )

    @app.get("/apps/{package}", response_class=HTMLResponse)
    def app_page(request: Request, package: str):
        screens, transitions = store.app_graph(package)
        if not screens and package not in {a["package"] for a in store.list_apps()}:
            raise HTTPException(404, "unknown app")
        terminals = {
            p["terminal_screen_id"]
            for s in screens
            for p in store.screen_detail(s.id)["policies"]
            if p["terminal_screen_id"] is not None
        }
        out_counts: dict[int, int] = {}
        for t in transitions:
            out_counts[t["from_screen"]] = (
                out_counts.get(t["from_screen"], 0) + t["count"]
            )
        return page(
            request,
            "app.html",
            package=package,
            roots=build_tree(
                screens,
                transitions,
                instance_screens=store.goal_side_effect_steps(package).instance_screens,
            ),
            names={s.id: s.name for s in screens},
            terminals=terminals,
            out_counts=out_counts,
            n_screens=len(screens),
        )

    @app.get("/screens/{screen_id}", response_class=HTMLResponse)
    def screen_page(request: Request, screen_id: int):
        try:
            detail = store.screen_detail(screen_id)
        except KeyError:
            raise HTTPException(404, "unknown screen") from None
        screens, transitions = store.app_graph(detail["package"])
        names = {s.id: s.name for s in screens}
        return page(
            request,
            "screen.html",
            s=detail,
            names=names,
            incoming=[t for t in transitions if t["to_screen"] == screen_id],
            outgoing=[t for t in transitions if t["from_screen"] == screen_id],
        )

    @app.get("/screens/{screen_id}/thumbnail.jpg")
    def thumbnail(screen_id: int):
        data = store.thumbnail(screen_id)
        if data is None:
            raise HTTPException(404, "no thumbnail")
        return Response(data, media_type="image/jpeg")

    @app.get("/runs", response_class=HTMLResponse)
    def runs_page(request: Request):
        return page(request, "runs.html", runs=store.recent_runs(100))

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str):
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(404, "unknown run")
        items = timeline(store.run_steps(run_id), store.ai_calls(run_id))
        return page(request, "run.html", run=run, items=items)

    @app.get("/devices", response_class=HTMLResponse)
    def devices_page(request: Request):
        return page(request, "devices.html", devices=store.list_devices())

    @app.get("/devices/{device_id:path}", response_class=HTMLResponse)
    def device_page(request: Request, device_id: str):
        device = store.get_device(device_id)
        if device is None:
            raise HTTPException(404, "unknown device")
        return page(request, "device.html", d=device)

    @app.get("/events")
    async def events():
        async def gen():
            async for ev in event_stream(store, poll_interval):
                yield {"event": "change", "data": json.dumps(ev)}

        return EventSourceResponse(gen())

    return app
