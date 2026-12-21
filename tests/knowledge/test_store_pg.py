import threading

import pytest
from sqlalchemy import func, select, text

from adb_atlas.knowledge.models import Screen, ScreenFingerprint
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.fingerprint import Fingerprint

pytestmark = pytest.mark.postgres

KW = {
    "name": "L",
    "description": "",
    "is_obstacle": False,
    "thumbnail": None,
    "elements": [],
    "locale": "fr",
    "app_version": "1",
}


def test_concurrent_upsert_creates_one_screen(pg_store):
    fp = Fingerprint("k-concurrent", frozenset({"a", "b"}), False)
    n = 8
    barrier = threading.Barrier(n)
    ids: list[int] = []
    errors: list[BaseException] = []

    def work():
        try:
            barrier.wait()
            ids.append(pg_store.upsert_screen(fp, "com.m", ".Main", **KW).id)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(ids) == n and len(set(ids)) == 1
    with pg_store._sessions() as s:
        assert s.scalar(select(func.count()).select_from(ScreenFingerprint)) == 1
        assert s.scalar(select(func.count()).select_from(Screen)) == 1  # no orphan


def test_partial_unique_index_and_policies(pg_store):
    fp = Fingerprint("k-pol", frozenset({"a"}), False)
    sc = pg_store.upsert_screen(fp, "com.m", None, **KW)
    a = pg_store.save_policy(
        goal="G", screen_id=sc.id, recipe=[RecipeStep(type="back")], scope="goal"
    )
    b = pg_store.save_policy(
        goal="G", screen_id=sc.id, recipe=[RecipeStep(type="home")], scope="goal"
    )
    assert pg_store.get_policy("G", sc.id).id == b.id and a.id != b.id
    with pg_store._sessions() as s:
        idx = s.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname='uq_policies_active'")
        ).scalar()
    assert "WHERE" in idx and "coalesce" in idx.lower()


def test_notify_and_jsonb(pg_store):
    pg_store.notify("screen", {"id": 1})
    with pg_store._sessions() as s:
        typ = s.execute(
            text(
                "SELECT data_type FROM information_schema.columns WHERE table_name='screens' AND column_name='elements'"
            )
        ).scalar()
    assert typ == "jsonb"


def test_concurrent_save_policy_keeps_one_active(pg_store):
    from adb_atlas.knowledge.models import Policy

    sc = pg_store.upsert_screen(
        Fingerprint("k-sp", frozenset({"a"}), False), "com.m", None, **KW
    )
    n = 6
    barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def work(i):
        try:
            barrier.wait()
            pg_store.save_policy(
                goal="G",
                screen_id=sc.id,
                recipe=[RecipeStep(type="back")],
                scope="goal",
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    ts = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    with pg_store._sessions() as s:
        assert (
            s.scalar(
                select(func.count()).select_from(Policy).where(Policy.active.is_(True))
            )
            == 1
        )
        assert s.scalar(select(func.count()).select_from(Policy)) == n


def test_no_schema_drift(pg_store):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from adb_atlas.knowledge.models import Base

    with pg_store.engine.connect() as conn:
        diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diffs == []


def test_device_upsert_on_postgres(pg_store):
    from adb_atlas.contract import AppInfo, DeviceInfo

    pg_store.upsert_device(
        "d1", DeviceInfo(model="M", apps=[AppInfo(package="com.a", version="1")])
    )
    pg_store.upsert_device(
        "d1", DeviceInfo(locale="fr", apps=[AppInfo(package="com.a")])
    )
    d = pg_store.get_device("d1")
    assert d["model"] == "M" and d["locale"] == "fr"
    assert d["apps"] == [{"package": "com.a", "version": "1"}]
    assert [r["device_id"] for r in pg_store.list_devices()] == ["d1"]
    with pg_store._sessions() as s:
        typ = s.execute(
            text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_name='devices' AND column_name='apps'"
            )
        ).scalar()
    assert typ == "jsonb"


def test_ai_calls_on_postgres_notify_and_cascade(pg_store):
    import json

    import psycopg
    from sqlalchemy import delete

    from adb_atlas.knowledge.models import Run
    from adb_atlas.web.live import conninfo

    run_id = pg_store.create_run("d", "G", {})
    with psycopg.connect(conninfo(pg_store.db_url), autocommit=True) as conn:
        conn.execute("LISTEN atlas_events")
        call_id = pg_store.add_ai_call(
            run_id,
            step_idx=0,
            model="m",
            hint=None,
            request={"goal": "G", "has_screenshot": False},
            attempts=[{"raw_response": "{}", "error": None, "latency_ms": 1}],
            response=None,
            outcome="error",
            error="boom",
            total_latency_ms=1,
        )
        events = [json.loads(n.payload) for n in conn.notifies(timeout=2, stop_after=2)]
    assert {"type": "ai_call", "id": call_id, "run_id": run_id} in events
    assert pg_store.ai_calls(run_id)[0]["request"]["goal"] == "G"
    assert pg_store.recent_runs()[0]["ai_calls"] == 1
    with pg_store._sessions.begin() as s:
        s.execute(delete(Run).where(Run.id == run_id))
    assert pg_store.ai_calls(run_id) == []


def test_instance_templates_on_postgres(pg_store):
    fp = Fingerprint("k-inst", frozenset({"a"}), False)
    screen = pg_store.upsert_screen(fp, "com.m", ".Main", **KW)
    p = pg_store.save_policy(
        goal="G",
        screen_id=screen.id,
        recipe=[RecipeStep(type="back")],
        scope="goal",
        instance_templates=["{contact}"],
    )
    assert pg_store.get_policy("G", screen.id).instance_templates == ("{contact}",)
    with pg_store.engine.connect() as conn:
        kind = conn.execute(
            text("SELECT jsonb_typeof(instance_templates) FROM policies WHERE id=:i"),
            {"i": p.id},
        ).scalar_one()
    assert kind == "array"
    from adb_atlas.contract import Selector
    from adb_atlas.instance import InstanceNode

    node = InstanceNode(template="{contact}", selector=Selector(resource_id="x:id/t"))
    pg_store.update_policy_recipe(
        p.id, [RecipeStep(type="back")], instance_nodes=[node]
    )
    assert pg_store.get_policy("G", screen.id).instance_nodes == (node,)
    with pg_store.engine.connect() as conn:
        kind = conn.execute(
            text("SELECT jsonb_typeof(instance_nodes) FROM policies WHERE id=:i"),
            {"i": p.id},
        ).scalar_one()
    assert kind == "array"


def test_per_run_timeout_on_postgres(pg_store):
    from datetime import timedelta

    from sqlalchemy import update

    from adb_atlas.knowledge.models import Run, utcnow

    waiting = pg_store.create_run("dev", "G", {}, timeout_s=3 * 3600)
    default = pg_store.create_run("dev", "G2", {})
    with pg_store._sessions.begin() as s:
        s.execute(
            update(Run)
            .where(Run.id.in_([waiting, default]))
            .values(updated_at=utcnow() - timedelta(hours=2))
        )
    assert pg_store.expire_stale_runs(timedelta(minutes=30)) == 1
    statuses = {r["id"]: r["status"] for r in pg_store.recent_runs()}
    assert statuses[waiting] == "running" and statuses[default] == "expired"


def test_screen_home_flag_on_postgres(pg_store):
    fp = Fingerprint("k-home", frozenset({"a"}), False)
    sid = pg_store.upsert_screen(fp, "app.home", None, **KW).id
    assert pg_store.get_screen(sid).is_home is False
    pg_store.set_screen_home(sid, True)
    assert pg_store.get_screen(sid).is_home is True
    assert pg_store.screen_detail(sid)["is_home"] is True
    with pg_store.engine.connect() as conn:
        default = conn.execute(
            text(
                "SELECT column_default, is_nullable FROM information_schema.columns "
                "WHERE table_name='screens' AND column_name='is_home'"
            )
        ).one()
    assert default[0] == "false" and default[1] == "NO"
