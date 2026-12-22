"""AI call log: one `ai_calls` row per navigator decide, secrets redacted, no pixels."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from adb_atlas.ai.schema import AiCallTrace, NavigatorRequest, NavigatorResponse

RAW_LIMIT = 20_000  # characters kept of each raw LLM answer
ERROR_LIMIT = 2_000  # characters kept of each error
Outcome = Literal["ok", "invalid", "error"]


def truncate(value: str | None, limit: int) -> str | None:
    if value is None or len(value) <= limit:
        return value
    return f"{value[:limit]}… [truncated]"


def redact_json(value: Any, redact: Callable[[str], str] | None) -> Any:
    """Every string of a JSON-like value (keys included) through `redact`."""
    if redact is None:
        return value
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_json(v, redact) for v in value]
    if isinstance(value, dict):
        return {redact(str(k)): redact_json(v, redact) for k, v in value.items()}
    return value


def request_summary(req: NavigatorRequest) -> dict[str, Any]:
    """What the AI was asked, without the screenshot bytes."""
    return {
        "goal": req.goal,
        "variables": [v.model_dump() for v in req.variables],  # secrets: value None
        "elements": list(req.elements),  # already secret-redacted
        "history": list(req.history),
        "previous_screen": req.previous_screen,
        "installed_apps_count": (
            None if req.installed_apps is None else len(req.installed_apps)
        ),
        "installed_apps_omitted": req.installed_apps_omitted,
        "query_result": req.query_result,
        "has_screenshot": req.screenshot is not None,
        "entity_vars": list(req.entity_vars),
        "resolvables": [r.model_dump(mode="json") for r in req.resolvables],
        "generatable": [
            {"name": g.name, "kind": g.kind, "hint": g.hint} for g in req.generatable
        ],
    }


def ai_call_row(
    *,
    req: NavigatorRequest,
    trace: AiCallTrace | None,
    resp: NavigatorResponse | None,
    outcome: Outcome,
    error: str | None,
    step_idx: int,
    model: str | None,
    latency_ms: int,
    redact: Callable[[str], str] | None,
) -> dict[str, Any]:
    """Fields of an ai_calls row: redacted first, then truncated (a cut never
    splits a secret out of the redactor's reach)."""

    def clean(value: str) -> str:  # PostgreSQL text/JSONB reject NUL
        value = value.replace("\x00", "")
        return redact(value) if redact else value

    def text(value: str | None, limit: int) -> str | None:
        if value is None:
            return None
        return truncate(clean(value), limit)

    name = text(trace.model if trace is not None and trace.model else model, 255)
    attempts = [
        {
            "raw_response": text(a.raw_response, RAW_LIMIT),
            "error": text(a.error, ERROR_LIMIT),
            "latency_ms": a.latency_ms,
        }
        for a in (trace.attempts if trace is not None else [])
    ]
    return {
        "step_idx": step_idx,
        "model": name[:255] if name else None,
        "hint": text(req.hint, ERROR_LIMIT),
        "request": redact_json(request_summary(req), clean),
        "attempts": attempts,
        "response": redact_json(resp.model_dump(mode="json"), clean) if resp else None,
        "outcome": outcome,
        "error": text(error, ERROR_LIMIT),
        "total_latency_ms": latency_ms,
    }


def summary_line(row: dict[str, Any]) -> str:
    """One CLI line (fields already redacted)."""
    hint = row["hint"] or "-"
    if len(hint) > 80:
        hint = hint[:80] + "…"
    extra = f" — {row['error'][:120]}" if row["error"] else ""
    return (
        f"[ai call] {row['outcome']} {row['total_latency_ms']} ms "
        f"({len(row['attempts'])} attempt(s)) hint: {hint}{extra}"
    )
