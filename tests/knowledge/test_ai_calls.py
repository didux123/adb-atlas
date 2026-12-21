"""Task 14: ai_calls table (store round trip, change marker, migration 0004)."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

import adb_atlas.knowledge.store as store_mod
from adb_atlas.knowledge.store import upgrade


def _row(**kw):
    base = {
        "step_idx": 0,
        "model": "mistral/x",
        "hint": "loop",
        "request": {
            "goal": "G",
            "elements": ["#1 Button 'OK'"],
            "has_screenshot": True,
        },
        "attempts": [{"raw_response": "{}", "error": None, "latency_ms": 12}],
        "response": {"screen_name": "Liste"},
        "outcome": "ok",
        "error": None,
        "total_latency_ms": 15,
    }
    base.update(kw)
    return base


def test_add_and_list_ai_calls(store):
    run_id = store.create_run("d", "G", {})
    other = store.create_run("d", "H", {})
    first = store.add_ai_call(run_id, **_row())
    second = store.add_ai_call(
        run_id, **_row(step_idx=None, outcome="error", response=None, error="boom")
    )
    store.add_ai_call(other, **_row())
    rows = store.ai_calls(run_id)
    assert [r["id"] for r in rows] == [first, second]
    r = rows[0]
    assert r["run_id"] == run_id and r["step_idx"] == 0 and r["model"] == "mistral/x"
    assert r["request"]["elements"] == ["#1 Button 'OK'"]
    assert r["attempts"][0]["latency_ms"] == 12
    assert r["response"] == {"screen_name": "Liste"}
    assert r["outcome"] == "ok" and r["total_latency_ms"] == 15 and r["created_at"]
    assert rows[1]["error"] == "boom" and rows[1]["response"] is None


def test_recent_runs_count_ai_calls(store):
    run_id = store.create_run("d", "G", {})
    empty = store.create_run("d", "H", {})
    store.add_ai_call(run_id, **_row())
    store.add_ai_call(run_id, **_row())
    counts = {r["id"]: r["ai_calls"] for r in store.recent_runs()}
    assert counts == {run_id: 2, empty: 0}


def test_ai_call_changes_the_marker(store):
    run_id = store.create_run("d", "G", {})
    before = store.last_change_marker()
    store.add_ai_call(run_id, **_row())
    assert store.last_change_marker() != before


def test_sqlite_downgrade_0004_drops_ai_calls(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'atlas.db'}"
    upgrade(url)
    engine = create_engine(url)
    assert "ai_calls" in inspect(engine).get_table_names()
    engine.dispose()
    cfg = Config()
    cfg.set_main_option(
        "script_location",
        str(Path(store_mod.__file__).resolve().parent.parent / "migrations"),
    )
    cfg.attributes["db_url"] = url
    command.downgrade(cfg, "0003")
    engine = create_engine(url)
    tables = inspect(engine).get_table_names()
    engine.dispose()
    assert "ai_calls" not in tables and "devices" in tables
    upgrade(url)  # and back up again
