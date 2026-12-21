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


def _cfg(url):
    from pathlib import Path

    import adb_atlas.knowledge.store as store_mod

    cfg = Config()
    cfg.set_main_option(
        "script_location",
        str(Path(store_mod.__file__).resolve().parent.parent / "migrations"),
    )
    cfg.attributes["db_url"] = url
    return cfg


def test_sqlite_0005_backfills_and_downgrades_instance_templates(tmp_path):
    url = _url(tmp_path)
    cfg = _cfg(url)
    command.upgrade(cfg, "0004")
    engine = create_engine(url)
    with engine.begin() as conn:  # a policy learned before task 15
        conn.execute(
            text(
                "INSERT INTO apps (package, app_versions, first_seen, "
                "last_seen) VALUES ('p', '[]', '2026-01-01', '2026-01-01')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO screens (id, package, name, description, is_obstacle, "
                "elements, locales, app_versions, first_seen, last_seen, hits) VALUES "
                "(1, 'p', 'n', '', 0, '[]', '[]', '[]', '2026-01-01', '2026-01-01', 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO policies (id, scope, goal, screen_id, recipe, completes_goal,"
                " source, success, failure, consecutive_failures, active, created_at, "
                "updated_at) VALUES (1, 'goal', 'G', 1, '[]', 0, 'ai', 0, 0, 0, 1, "
                "'2026-01-01', '2026-01-01')"
            )
        )
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        value = conn.execute(
            text("SELECT instance_templates FROM policies WHERE id=1")
        ).scalar_one()
    assert value == "[]"
    command.downgrade(cfg, "0004")
    cols = {c["name"] for c in inspect(engine).get_columns("policies")}
    with engine.connect() as conn:
        indexes = set(
            conn.execute(
                text("SELECT name FROM sqlite_master WHERE tbl_name='policies'")
            ).scalars()
        )
    engine.dispose()
    assert "instance_templates" not in cols
    assert "uq_policies_active" in indexes


def test_sqlite_0006_adds_and_drops_instance_nodes(tmp_path):
    url = _url(tmp_path)
    cfg = _cfg(url)
    command.upgrade(cfg, "0005")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO apps (package, app_versions, first_seen, "
                "last_seen) VALUES ('p', '[]', '2026-01-01', '2026-01-01')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO screens (id, package, name, description, is_obstacle, "
                "elements, locales, app_versions, first_seen, last_seen, hits) VALUES "
                "(1, 'p', 'n', '', 0, '[]', '[]', '[]', '2026-01-01', '2026-01-01', 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO policies (id, scope, goal, screen_id, recipe, completes_goal,"
                " source, success, failure, consecutive_failures, active, created_at, "
                "updated_at, instance_templates) VALUES (1, 'goal', 'G', 1, '[]', 0, "
                "'ai', 0, 0, 0, 1, '2026-01-01', '2026-01-01', '[\"{contact}\"]')"
            )
        )
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        value = conn.execute(
            text("SELECT instance_nodes FROM policies WHERE id=1")
        ).scalar_one()
    assert value == "[]"
    from adb_atlas.knowledge.store import AtlasStore

    legacy = AtlasStore(url).get_policy("G", 1)
    assert legacy.instance_templates == ("{contact}",)  # never loses the template
    assert [n.template for n in legacy.instance_nodes] == ["{contact}"]
    command.downgrade(cfg, "0005")
    cols = {c["name"] for c in inspect(engine).get_columns("policies")}
    with engine.connect() as conn:
        indexes = set(
            conn.execute(
                text("SELECT name FROM sqlite_master WHERE tbl_name='policies'")
            ).scalars()
        )
    engine.dispose()
    assert "instance_nodes" not in cols and "instance_templates" in cols
    assert "uq_policies_active" in indexes


def test_sqlite_0008_adds_and_drops_is_home(tmp_path):
    url = _url(tmp_path)
    cfg = _cfg(url)
    command.upgrade(cfg, "0007")
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO apps (package, app_versions, first_seen, "
                "last_seen) VALUES ('p', '[]', '2026-01-01', '2026-01-01')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO screens (id, package, name, description, is_obstacle, "
                "elements, locales, app_versions, first_seen, last_seen, hits) VALUES "
                "(1, 'p', 'n', '', 0, '[]', '[]', '[]', '2026-01-01', '2026-01-01', 0)"
            )
        )
    command.upgrade(cfg, "head")
    from adb_atlas.knowledge.store import AtlasStore

    s = AtlasStore(url)
    assert s.get_screen(1).is_home is False  # existing screens: not home
    s.set_screen_home(1, True)
    assert s.get_screen(1).is_home is True
    s.engine.dispose()
    command.downgrade(cfg, "0007")
    cols = {c["name"] for c in inspect(engine).get_columns("screens")}
    engine.dispose()
    assert "is_home" not in cols and "hits" in cols
