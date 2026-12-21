"""Alembic migrations on SQLite: head matches the models, 0002 downgrades."""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from adb_atlas.knowledge.models import Base
from adb_atlas.knowledge.store import upgrade


def _url(tmp_path) -> str:
    return f"sqlite+pysqlite:///{tmp_path / 'atlas.db'}"


def test_sqlite_head_has_no_schema_drift(tmp_path):
    url = _url(tmp_path)
    upgrade(url)
    engine = create_engine(url)
    with engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diffs == []
    with engine.connect() as conn:  # expression index survived the rebuild
        sql = conn.execute(
            text("SELECT sql FROM sqlite_master WHERE name='uq_policies_active'")
        ).scalar_one()
    engine.dispose()
    assert "coalesce" in sql.lower() and "active" in sql.lower()


def test_sqlite_downgrade_0002_drops_terminal_screen(tmp_path):
    from pathlib import Path

    import adb_atlas.knowledge.store as store_mod

    url = _url(tmp_path)
    upgrade(url)
    cfg = Config()
    cfg.set_main_option(
        "script_location",
        str(Path(store_mod.__file__).resolve().parent.parent / "migrations"),
    )
    cfg.attributes["db_url"] = url
    command.downgrade(cfg, "0001")
    engine = create_engine(url)
    cols = {c["name"] for c in inspect(engine).get_columns("policies")}
    with engine.connect() as conn:
        indexes = set(
            conn.execute(
                text("SELECT name FROM sqlite_master WHERE tbl_name='policies'")
            ).scalars()
        )
    engine.dispose()
    assert "terminal_screen_id" not in cols
    assert "uq_policies_active" in indexes
