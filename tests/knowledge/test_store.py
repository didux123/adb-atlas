from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from adb_atlas.knowledge.models import Run, Screen, utcnow
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.fingerprint import compute_fingerprint, similarity
from adb_atlas.screen.parse import parse_dump

FIXTURES = Path(__file__).parent.parent / "fixtures" / "dumps"
PKG = "com.m"
KW = {
    "name": "Liste",
    "description": "",
    "is_obstacle": False,
    "thumbnail": None,
    "elements": [],
    "locale": "fr-FR",
    "app_version": "1",
}


def _fp(xml: str):
    return compute_fingerprint(parse_dump(xml), PKG, ".Main", (1080, 2400))


@pytest.fixture
def fp_list():
    return _fp((FIXTURES / "messages_list_3.xml").read_text(encoding="utf-8"))


@pytest.fixture
def fp_list_with_banner(fp_list):
    xml = (FIXTURES / "messages_list_3.xml").read_text(encoding="utf-8")
    anchor = '<node index="1" text="" resource-id="com.google.android.apps.messaging:id/conversation_list"'
    assert anchor in xml
    banner = (
        '<node index="9" text="" resource-id="com.google.android.apps.messaging:id/promo_banner" '
        'class="android.widget.LinearLayout" package="com.google.android.apps.messaging" '
        'content-desc="" checkable="false" checked="false" clickable="true" enabled="true" '
        'focusable="false" focused="false" scrollable="false" long-clickable="false" '
        'password="false" selected="false" bounds="[0,1900][1080,2040]" />'
    )
    fp = _fp(xml.replace(anchor, banner + anchor, 1))
    assert fp.key != fp_list.key
    assert similarity(fp.paths, fp_list.paths) >= 0.85
    return fp


@pytest.fixture
def screen(store, fp_list):
    return store.upsert_screen(fp_list, PKG, ".Main", **KW)


def test_upsert_screen_is_idempotent(store, fp_list):
    a = store.upsert_screen(fp_list, PKG, ".Main", **KW)
    b = store.upsert_screen(
        fp_list, PKG, ".Main", **{**KW, "name": "Autre", "locale": "en-US"}
    )
    assert a.id == b.id
    assert b.name == "Liste"
    with store._sessions() as s:
        assert s.scalar(select(func.count()).select_from(Screen)) == 1
        assert sorted(s.get(Screen, a.id).locales) == ["en-US", "fr-FR"]


def test_fuzzy_match_adds_variant(store, fp_list, fp_list_with_banner):
    s = store.upsert_screen(fp_list, PKG, ".Main", **KW)
    assert store.match_screen(fp_list_with_banner, PKG, ".Main", 0.85).id == s.id
    assert (
        store.match_screen(fp_list_with_banner, PKG, ".Main", 0.99).id == s.id
    )  # exact now


def test_fuzzy_match_respects_threshold_package_and_activity(
    store, fp_list, fp_list_with_banner
):
    store.upsert_screen(fp_list, PKG, ".Main", **KW)
    assert store.match_screen(fp_list_with_banner, PKG, ".Main", 0.999) is None
    assert store.match_screen(fp_list_with_banner, "com.other", ".Main", 0.5) is None
    assert store.match_screen(fp_list_with_banner, PKG, ".Other", 0.5) is None
    assert store.match_screen(fp_list_with_banner, PKG, None, 0.5) is None


def test_fuzzy_match_null_activity(store, fp_list, fp_list_with_banner):
    s = store.upsert_screen(fp_list, PKG, None, **KW)
    assert store.match_screen(fp_list_with_banner, PKG, None, 0.85).id == s.id


def test_sparse_match_by_hamming(store):
    from adb_atlas.screen.fingerprint import Fingerprint

    def sp(digest):
        return Fingerprint(
            f"phash:{PKG}:{digest}", frozenset({f"phash:{digest}"}), True
        )

    s = store.upsert_screen(sp("ffffffffffffffff"), PKG, None, **KW)
    near = sp("fffffffffffffc0f")  # 6 bits away
    far = sp("ffffffffffff0000")  # 16 bits away
    assert store.match_screen(near, PKG, None, 0.85).id == s.id
    assert store.match_screen(far, PKG, None, 0.85) is None


def test_goal_policy_preferred_over_global(store, screen):
    g = store.save_policy(
        goal=None, screen_id=screen.id, recipe=[RecipeStep(type="back")], scope="global"
    )
    p = store.save_policy(
        goal="G", screen_id=screen.id, recipe=[RecipeStep(type="home")], scope="goal"
    )
    assert store.get_policy("G", screen.id).id == p.id
    assert store.get_policy("Other", screen.id).id == g.id
    assert store.get_policy("G", screen.id).recipe == [RecipeStep(type="home")]


def test_two_failures_deactivate(store, screen):
    p = store.save_policy(
        goal="G", screen_id=screen.id, recipe=[RecipeStep(type="back")], scope="goal"
    )
    store.record_policy_failure(p.id, 2)
    assert store.get_policy("G", screen.id) is not None
    rec = store.record_policy_failure(p.id, 2)
    assert rec.active is False
    assert store.get_policy("G", screen.id) is None


def test_confirm_resets_consecutive(store, screen):
    p = store.save_policy(
        goal="G", screen_id=screen.id, recipe=[RecipeStep(type="back")], scope="goal"
    )
    store.record_policy_failure(p.id, 2)
    store.confirm_policies([p.id])
    rec = store.record_policy_failure(p.id, 2)
    assert (
        rec.active
        and rec.success == 1
        and rec.failure == 2
        and rec.consecutive_failures == 1
    )


def test_save_policy_replaces_previous(store, screen):
    store.save_policy(
        goal="G", screen_id=screen.id, recipe=[RecipeStep(type="back")], scope="goal"
    )
    new = store.save_policy(
        goal="G", screen_id=screen.id, recipe=[RecipeStep(type="home")], scope="goal"
    )
    assert store.get_policy("G", screen.id).id == new.id
    store.save_policy(
        goal=None, screen_id=screen.id, recipe=[RecipeStep(type="back")], scope="global"
    )
    new_g = store.save_policy(
        goal=None, screen_id=screen.id, recipe=[RecipeStep(type="home")], scope="global"
    )
    assert store.get_policy("Zzz", screen.id).id == new_g.id


def test_mark_completes_and_update_recipe(store, screen):
    p = store.save_policy(
        goal="G", screen_id=screen.id, recipe=[RecipeStep(type="back")], scope="goal"
    )
    store.mark_completes_goal(p.id)
    store.update_policy_recipe(p.id, [RecipeStep(type="home"), RecipeStep(type="back")])
    got = store.get_policy("G", screen.id)
    assert got.completes_goal and [s.type for s in got.recipe] == ["home", "back"]


def test_record_transition_counts(store, screen, fp_list_with_banner):
    other = store.upsert_screen(fp_list_with_banner, PKG, ".Other", **KW)
    act = RecipeStep(type="back")
    store.record_transition(screen.id, other.id, "G", act)
    store.record_transition(screen.id, other.id, "G", act)
    screens, transitions = store.app_graph(PKG)
    assert {s.id for s in screens} == {screen.id, other.id}
    assert len(transitions) == 1 and transitions[0]["count"] == 2


def test_touch_screen(store, screen):
    store.touch_screen(screen.id, "de-DE", "2")
    store.touch_screen(screen.id, "de-DE", "2")
    d = store.screen_detail(screen.id)
    assert d["hits"] == 2 and "de-DE" in d["locales"] and "2" in d["app_versions"]
    assert d["variants"] == 1


def test_expire_stale_runs(store):
    rid = store.create_run("dev", "G", {})
    fresh = store.create_run("dev", "G2", {})
    done = store.create_run("dev", "G3", {})
    store.set_run_status(done, "done")
    with store._sessions.begin() as s:
        s.execute(
            update(Run)
            .where(Run.id.in_([rid, done]))
            .values(updated_at=utcnow() - timedelta(hours=2))
        )
    assert store.expire_stale_runs(timedelta(minutes=30)) == 1
    statuses = {r["id"]: r["status"] for r in store.recent_runs()}
    assert statuses == {rid: "expired", fresh: "running", done: "done"}


def test_run_steps_and_reads(store, screen):
    rid = store.create_run("dev", "G", {"msg": "***"})
    s1 = store.add_run_step(
        rid, screen_id=screen.id, action={"type": "back"}, source="ai"
    )
    store.add_run_step(rid, screen_id=screen.id, source="policy")
    store.update_run_step(s1, executed=True)
    steps = store.run_steps(rid)
    assert [s["idx"] for s in steps] == [0, 1] and steps[0]["executed"] is True
    assert store.recent_runs()[0]["variables"] == {"msg": "***"}
    assert store.list_apps()[0]["screens"] == 1
    assert store.thumbnail(screen.id) is None
    assert isinstance(store.last_change_marker(), str)
    m1 = store.last_change_marker()
    store.touch_screen(screen.id, None, None)
    assert store.last_change_marker() != m1


def test_notify_noop_on_sqlite(store):
    store.notify("screen", {"id": 1})


def test_goal_scope_requires_goal(store, screen):
    for bad in (None, ""):
        with pytest.raises(ValueError):
            store.save_policy(goal=bad, screen_id=screen.id, recipe=[], scope="goal")


def test_global_scope_requires_no_goal(store, screen):
    with pytest.raises(ValueError):
        store.save_policy(goal="G", screen_id=screen.id, recipe=[], scope="global")


def test_sqlite_partial_unique_index(store, screen):
    from adb_atlas.knowledge.models import Policy

    def row(active):
        return Policy(
            scope="goal", goal="G", screen_id=screen.id, recipe=[], active=active
        )

    with store._sessions.begin() as s:
        s.add_all([row(False), row(False), row(True)])  # inactive duplicates are fine
    with pytest.raises(IntegrityError), store._sessions.begin() as s:
        s.add(row(True))


class _Spy:
    def __init__(self, store):
        self.calls = []
        orig = store._notify

        def spy(session, event, payload):
            self.calls.append((event, payload))
            orig(session, event, payload)

        store._notify = spy


def test_notify_existing_screen_and_variant(store, fp_list, fp_list_with_banner):
    s = store.upsert_screen(fp_list, PKG, ".Main", **KW)
    spy = _Spy(store)
    store.upsert_screen(fp_list, PKG, ".Main", **KW)
    store.match_screen(fp_list_with_banner, PKG, ".Main", 0.85)
    assert spy.calls == [("screen", {"id": s.id}), ("screen", {"id": s.id})]


def test_expire_notifies_per_run(store):
    ids = [store.create_run("d", "G", {}) for _ in range(2)]
    with store._sessions.begin() as s:
        s.execute(update(Run).values(updated_at=utcnow() - timedelta(hours=2)))
    spy = _Spy(store)
    assert store.expire_stale_runs(timedelta(minutes=30)) == 2
    assert sorted(p["id"] for e, p in spy.calls if e == "run") == sorted(ids)


def test_instance_templates_saved_updated_and_shown(store, screen):
    back = [RecipeStep(type="back")]
    p = store.save_policy(
        goal="G",
        screen_id=screen.id,
        recipe=back,
        scope="goal",
        instance_templates=["{contact}"],
    )
    assert store.get_policy("G", screen.id).instance_templates == ("{contact}",)
    store.update_policy_recipe(p.id, back, instance_templates=["{contact}", "{x}"])
    assert store.get_policy("G", screen.id).instance_templates == ("{contact}", "{x}")
    store.update_policy_recipe(p.id, back)  # recipe only: templates kept
    assert store.get_policy("G", screen.id).instance_templates == ("{contact}", "{x}")
    detail = store.screen_detail(screen.id)["policies"][0]
    assert detail["instance_templates"] == ["{contact}", "{x}"]
    g = store.save_policy(
        goal=None,
        screen_id=screen.id,
        recipe=back,
        scope="global",
        instance_templates=["{contact}"],
    )
    assert g.instance_templates == ()  # a global obstacle never has one
    plain = store.save_policy(goal="H", screen_id=screen.id, recipe=back, scope="goal")
    assert plain.instance_templates == ()


def test_instance_nodes_saved_with_selector_and_kept_in_sync(store, screen):
    from adb_atlas.contract import Selector
    from adb_atlas.instance import InstanceNode

    back = [RecipeStep(type="back")]
    header = InstanceNode(
        template="{contact}", selector=Selector(resource_id="x:id/title")
    )
    p = store.save_policy(
        goal="G",
        screen_id=screen.id,
        recipe=back,
        scope="goal",
        instance_nodes=[header],
    )
    got = store.get_policy("G", screen.id)
    assert got.instance_nodes == (header,)
    assert got.instance_templates == ("{contact}",)
    # update: nodes replace; templates follow
    other = InstanceNode(template="{p}")
    store.update_policy_recipe(p.id, back, instance_nodes=[header, other])
    got = store.get_policy("G", screen.id)
    assert got.instance_nodes == (header, other)
    assert got.instance_templates == ("{contact}", "{p}")
    detail = store.screen_detail(screen.id)["policies"][0]
    assert detail["instance_templates"] == ["{contact}", "{p}"]
    assert detail["instance_nodes"][0]["selector"]["resource_id"] == "x:id/title"
    g = store.save_policy(
        goal=None,
        screen_id=screen.id,
        recipe=back,
        scope="global",
        instance_nodes=[header],
    )
    assert g.instance_nodes == () and g.instance_templates == ()


def test_side_effect_instance_screens_are_recipe_screens_only(store, screen):
    from adb_atlas.screen.fingerprint import Fingerprint

    fp = Fingerprint("k-term", frozenset({"t"}), False)
    term = store.upsert_screen(fp, screen.package, ".T", **KW)
    p = store.save_policy(
        goal="G",
        screen_id=screen.id,
        recipe=[RecipeStep(type="back")],
        scope="goal",
        instance_templates=["{contact}"],
    )
    store.set_terminal_screen(p.id, term.id)
    fx = store.goal_side_effect_steps(screen.package)
    assert fx.instance_screens == frozenset({screen.id})
    assert term.id in fx.terminals


def test_expire_honours_per_run_timeout(store):
    long_wait = store.create_run("dev", "G", {}, timeout_s=3 * 3600)
    short = store.create_run("dev", "G2", {}, timeout_s=60)
    default = store.create_run("dev", "G3", {})
    with store._sessions.begin() as s:
        s.execute(
            update(Run)
            .where(Run.id.in_([long_wait, default]))
            .values(updated_at=utcnow() - timedelta(hours=2))
        )
        s.execute(
            update(Run)
            .where(Run.id == short)
            .values(updated_at=utcnow() - timedelta(minutes=2))
        )
    assert store.expire_stale_runs(timedelta(minutes=30)) == 2
    statuses = {r["id"]: r["status"] for r in store.recent_runs()}
    assert statuses == {long_wait: "running", short: "expired", default: "expired"}


def test_expire_survives_absurd_stored_timeout(store):
    huge = store.create_run("dev", "G", {}, timeout_s=2**62)
    stale = store.create_run("dev", "G2", {})
    with store._sessions.begin() as s:
        s.execute(
            update(Run)
            .where(Run.id.in_([huge, stale]))
            .values(updated_at=utcnow() - timedelta(hours=2))
        )
    assert store.expire_stale_runs(timedelta(minutes=30)) == 1
    statuses = {r["id"]: r["status"] for r in store.recent_runs()}
    assert statuses == {huge: "running", stale: "expired"}
