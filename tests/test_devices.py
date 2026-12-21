"""Device profile (spec §5.10): store upsert/merge, Atlas API, query data parsing."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from adb_atlas import Atlas, AtlasConfig
from adb_atlas.contract import Action, AppInfo, DeviceInfo, Observation, Outcome
from adb_atlas.devices import (
    MAX_PROMPT_APPS,
    device_info_from_data,
    installed_packages,
    query_result,
)
from adb_atlas.knowledge.store import upgrade


def info(**kw) -> DeviceInfo:
    return DeviceInfo(**kw)


# ---- contract --------------------------------------------------------------------


def test_contract_fields_default_to_none():
    o = Observation(ui_dump="<x/>", package="p", screen_size=(1, 2))
    assert o.device_info is None
    assert Outcome(ok=True).data is None
    a = Action(type="query", query="installed_apps", source="ai")
    assert a.query == "installed_apps"
    d = DeviceInfo()
    assert d.apps is None and d.model is None and d.screen_size is None
    with pytest.raises(ValueError):
        Action(type="query", query="rm -rf", source="ai")


# ---- store -----------------------------------------------------------------------


def test_upsert_creates_and_get_returns_profile(store):
    assert store.get_device("d1") is None
    store.upsert_device(
        "d1",
        info(
            model="Redmi 9A",
            manufacturer="Xiaomi",
            android_version="10",
            locale="fr-FR",
            screen_size=(720, 1600),
            apps=[AppInfo(package="com.b"), AppInfo(package="com.a", version="2")],
        ),
    )
    d = store.get_device("d1")
    assert d["device_id"] == "d1" and d["model"] == "Redmi 9A"
    assert d["manufacturer"] == "Xiaomi" and d["android_version"] == "10"
    assert d["locale"] == "fr-FR" and d["screen_size"] == [720, 1600]
    assert d["apps"] == [
        {"package": "com.a", "version": "2"},
        {"package": "com.b", "version": None},
    ]
    assert d["app_count"] == 2 and d["updated_at"]


def test_upsert_merges_none_fields_keep_old_values(store):
    store.upsert_device(
        "d1",
        info(model="M", locale="fr", apps=[AppInfo(package="com.a", version="1")]),
    )
    store.upsert_device("d1", info(android_version="11"))  # apps None = unknown
    d = store.get_device("d1")
    assert (d["model"], d["locale"], d["android_version"]) == ("M", "fr", "11")
    assert d["apps"] == [{"package": "com.a", "version": "1"}]
    # a new list replaces the old one, keeping versions already known
    store.upsert_device(
        "d1", info(apps=[AppInfo(package="com.a"), AppInfo(package="com.c")])
    )
    assert store.get_device("d1")["apps"] == [
        {"package": "com.a", "version": "1"},
        {"package": "com.c", "version": None},
    ]
    store.upsert_device("d1", info(apps=[]))  # [] = none, not unknown
    d = store.get_device("d1")
    assert d["apps"] == [] and d["app_count"] == 0


def test_unknown_apps_count_is_none_and_duplicates_collapse(store):
    store.upsert_device("d0", info(model="X"))
    assert store.get_device("d0")["apps"] is None
    assert store.get_device("d0")["app_count"] is None
    store.upsert_device(
        "d0", info(apps=[AppInfo(package="com.a"), AppInfo(package="com.a")])
    )
    assert store.get_device("d0")["app_count"] == 1


def test_list_devices_sorted(store):
    store.upsert_device("zeta", info(model="Z"))
    store.upsert_device("alpha", info(apps=[AppInfo(package="com.a")]))
    rows = store.list_devices()
    assert [r["device_id"] for r in rows] == ["alpha", "zeta"]
    assert rows[0]["app_count"] == 1 and rows[1]["app_count"] is None


def test_device_change_moves_the_web_change_marker(store):
    before = store.last_change_marker()
    store.upsert_device("d1", info(model="M"))
    assert store.last_change_marker() != before


def test_atlas_update_device_and_device(store):
    atlas = Atlas(AtlasConfig(db_url=store.db_url), store=store)
    assert atlas.device("d") is None
    atlas.update_device("d", info(model="Pixel"))
    assert atlas.device("d")["model"] == "Pixel"


# ---- query data / prompt helpers -------------------------------------------------


def test_installed_packages():
    assert installed_packages(None) is None
    assert installed_packages({"apps": None}) is None
    assert installed_packages({"apps": []}) == []
    apps = [{"package": "com.b"}, {"package": "com.a"}, {"package": "com.b"}]
    assert installed_packages({"apps": apps}) == ["com.a", "com.b"]


def test_device_info_from_installed_apps_data_is_loose():
    got = device_info_from_data(
        "installed_apps",
        {"apps": [{"package": "com.a", "version": "3"}, "com.b", {"x": 1}, 42]},
    )
    assert got == DeviceInfo(
        apps=[AppInfo(package="com.a", version="3"), AppInfo(package="com.b")]
    )
    assert device_info_from_data("installed_apps", {"apps": "nope"}) is None
    assert device_info_from_data("installed_apps", {}) is None


def test_device_info_from_device_info_data_keeps_known_valid_keys():
    got = device_info_from_data(
        "device_info",
        {
            "model": "M",
            "screen_size": [720, 1600],
            "android_version": 10,  # wrong type: skipped, not fatal
            "evil": "ignored",
        },
    )
    assert got is not None and got.model == "M" and got.screen_size == (720, 1600)
    assert got.android_version is None
    assert device_info_from_data("current_app", {"package": "p"}) is None
    assert device_info_from_data("device_info", {"evil": 1}) is None


def test_query_result_for_the_ai():
    assert query_result("current_app", {"package": "p", "activity": ".A"}) == {
        "query": "current_app",
        "result": {"package": "p", "activity": ".A"},
    }
    apps = query_result("installed_apps", {"apps": [{"package": "a"}] * 3})
    assert apps["query"] == "installed_apps" and "Installed apps" in apps["result"]
    failed = query_result("device_info", None, error="adb gone")
    assert failed == {"query": "device_info", "error": "query failed: adb gone"}
    assert query_result("device_info", "not a dict")["error"].startswith("query failed")
    assert MAX_PROMPT_APPS == 300


# ---- migration 0003 --------------------------------------------------------------


def test_sqlite_downgrade_0003_drops_devices(tmp_path):
    import adb_atlas.knowledge.store as store_mod

    url = f"sqlite+pysqlite:///{tmp_path / 'atlas.db'}"
    upgrade(url)
    engine = create_engine(url)
    assert "devices" in inspect(engine).get_table_names()
    engine.dispose()
    cfg = Config()
    cfg.set_main_option(
        "script_location",
        str(Path(store_mod.__file__).resolve().parent.parent / "migrations"),
    )
    cfg.attributes["db_url"] = url
    command.downgrade(cfg, "0002")
    engine = create_engine(url)
    assert "devices" not in inspect(engine).get_table_names()
    engine.dispose()
    command.upgrade(cfg, "head")


def test_oversized_strings_are_truncated_not_raised(store):
    store.upsert_device(
        "d1", info(model="M" * 400, locale="l" * 100, android_version="9" * 100)
    )
    d = store.get_device("d1")
    assert len(d["model"]) == 255 and len(d["locale"]) == 64
    assert len(d["android_version"]) == 64


def test_third_party_apps_listed_first():
    apps = [
        {"package": "android.sys", "system": True},
        {"package": "com.z.user", "system": False},
        {"package": "com.a.unknown"},
    ]
    assert installed_packages({"apps": apps}) == [
        "com.a.unknown",
        "com.z.user",
        "android.sys",
    ]


def test_system_flag_kept_by_the_store(store):
    store.upsert_device(
        "d1",
        info(
            apps=[AppInfo(package="b", system=True), AppInfo(package="a", system=False)]
        ),
    )
    assert store.get_device("d1")["apps"] == [
        {"package": "a", "version": None, "system": False},
        {"package": "b", "version": None, "system": True},
    ]
