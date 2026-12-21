"""Task 18: app home flag (informational); task 19: navigate home = cold start."""

from helpers import ai_tap, idx_of, obs, resp

from adb_atlas import Atlas, AtlasConfig, Outcome
from adb_atlas.ai.schema import AiAction
from adb_atlas.contract import Action
from adb_atlas.engine import serve
from adb_atlas.knowledge.graph import default_root
from adb_atlas.knowledge.store import ScreenRecord
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.parse import parse_dump
from adb_atlas.testing import FakeNavigator

MESSAGING = "com.google.android.apps.messaging"
PKG = "com.test.home"
FIXTURE = {
    "LIST": "messages_list_3.xml",
    "CONV": "conversation_empty.xml",
    "POPUP": "popup_rate_app.xml",
}
FAB = idx_of("messages_list_3.xml", rid="start_chat_fab")


def o(key: str, package: str = PKG):
    return obs(FIXTURE[key], package=package)


def register(
    store, key: str, *, package: str = PKG, home: bool = False, obstacle=False
) -> int:
    ob = o(key, package)
    fp = serve.fingerprint(parse_dump(ob.ui_dump), ob, 3)
    sid = store.upsert_screen(
        fp,
        package,
        None,
        name=f"Screen {key}",
        description="",
        is_obstacle=obstacle,
        thumbnail=None,
        elements=[],
        locale=None,
        app_version=None,
    ).id
    if home:
        store.set_screen_home(sid, True)
    return sid


def nav_atlas(store, **config) -> tuple[Atlas, FakeNavigator]:
    nav = FakeNavigator([])
    return Atlas(
        AtlasConfig(db_url=store.db_url, **config), navigator=nav, store=store
    ), nav


# ---- AI flag, stored and sticky --------------------------------------------------


def test_navigator_response_flag_defaults_false():
    assert resp("X").is_app_home is False
    assert "is_app_home" in resp("X").model_json_schema()["properties"]


def test_prompt_explains_app_home():
    from adb_atlas.ai.prompt import system_prompt

    text = system_prompt()
    assert '"is_app_home"' in text
    assert "fresh launch" in text


def test_ai_flag_is_stored_and_sticky(atlas_factory, store):
    home = resp("Liste", actions=[ai_tap(FAB)])
    home.is_app_home = True
    nav = FakeNavigator([home, resp("Conversation", goal_reached=True)])
    run = atlas_factory(nav).start_run("d", "Ouvrir une conversation", {})
    assert run.next_step(obs("messages_list_3.xml")).type == "tap"
    run.report(Outcome(ok=True))
    assert run.next_step(obs("conversation_empty.xml")).type == "done"
    screens, _ = store.app_graph(MESSAGING)
    by_name = {s.name: s for s in screens}
    assert by_name["Liste"].is_home is True
    assert by_name["Conversation"].is_home is False
    assert store.screen_detail(by_name["Liste"].id)["is_home"] is True

    # a later run where the AI says false on the same screen: still home
    nav2 = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run2 = atlas_factory(nav2).start_run("d", "Autre but", {})
    assert run2.next_step(obs("messages_list_3.xml")).type == "tap"
    assert store.get_screen(by_name["Liste"].id).is_home is True


def test_ai_flag_ignored_on_obstacle_and_instance_screens(atlas_factory, store):
    pop = resp("Popup", actions=[ai_tap(0)], is_obstacle=True)
    pop.is_app_home = True
    nav = FakeNavigator([pop])
    run = atlas_factory(nav).start_run("d", "G", {})
    run.next_step(obs("popup_rate_app.xml"))
    send = idx_of("conversation_empty.xml", rid="send_message_button_icon")
    conv = resp("Conversation", [ai_tap(send)], screen_instance=["{contact}"])
    conv.is_app_home = True
    nav2 = FakeNavigator([conv])
    atlas_factory(nav2).start_run("d", "G {contact}", {"contact": "Paul"}).next_step(
        obs("conversation_empty.xml")
    )
    for package in ("com.example.app", MESSAGING):
        screens, _ = store.app_graph(package)
        assert screens
        assert not any(s.is_home for s in screens)


def test_set_screen_home_can_clear_a_wrong_flag(store):
    sid = register(store, "LIST", home=True)
    assert store.get_screen(sid).is_home is True
    store.set_screen_home(sid, False)
    assert store.get_screen(sid).is_home is False
    store.set_screen_home(9999, True)  # unknown screen: no error


# ---- home_screen ------------------------------------------------------------------


def test_home_screen_prefers_is_home_over_launch_app_root(store):
    """Resume scenario: launch_app lands on a conversation (Messages resumes)."""
    conv = register(store, "CONV")
    lst = register(store, "LIST")
    launcher = register(store, "POPUP", package="com.launcher")
    launch = RecipeStep(type="launch_app", package=PKG)
    for _ in range(3):
        store.record_transition(launcher, conv, "g", launch)
    atlas, _ = nav_atlas(store)
    assert atlas.home_screen(PKG) == conv  # old rule without any flag
    store.set_screen_home(lst, True)
    assert atlas.home_screen(PKG) == lst


def test_default_root_ranks_home_screens_by_hits_then_id():
    def rec(i, home=False, hits=0):
        return ScreenRecord(i, "p", None, f"s{i}", "", False, is_home=home, hits=hits)

    assert default_root([rec(1), rec(2, True, 1), rec(3, True, 5)], []) == 3
    assert default_root([rec(1), rec(2, True, 4), rec(3, True, 4)], []) == 2
    assert default_root([rec(1), rec(2)], []) == 1


# ---- navigate home = cold start (task 19) -----------------------------------------


def types(store, run_id) -> list[str]:
    return [s["action"]["type"] for s in store.run_steps(run_id)]


def dismiss_policy(store, screen_id: int, step: RecipeStep | None = None) -> None:
    policy = store.save_policy(
        scope="global",
        goal=None,
        screen_id=screen_id,
        recipe=[step or RecipeStep(type="back")],
    )
    store.confirm_policies([policy.id])


def test_navigate_home_from_conversation_cold_starts_then_done(store):
    register(store, "CONV")  # no screen flagged home, no edge: not needed
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    assert nr.target_screen_id is None
    a = nr.next_step(o("CONV"))
    assert a.type == "launch_app" and a.package == PKG and a.cold is True
    assert a.source == "atlas"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST")).type == "wait"  # unknown: maybe a splash
    nr.report(Outcome(ok=True))
    done = nr.next_step(o("LIST"))  # unknown screen of the app: done
    assert done.type == "done" and nr.status == "done"
    assert nav.requests == []
    steps = store.run_steps(nr.id)
    assert [s["action"]["type"] for s in steps] == ["launch_app", "wait", "done"]
    assert steps[0]["action"]["cold"] is True  # masked action keeps it
    row = next(r for r in store.recent_runs() if r["id"] == nr.id)
    assert row["goal"] == f"navigate:home:{PKG}" and row["status"] == "done"


def test_navigate_home_needs_no_known_screen(store):
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate_home("d", "com.none")  # never seen: no error
    assert nr.next_step(o("LIST", package="com.other")).cold is True
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST", package="com.none")).type == "wait"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST", package="com.none")).type == "done"
    assert nav.requests == []


def test_navigate_home_from_another_app(store):
    register(store, "POPUP", package="com.other")
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    a = nr.next_step(o("POPUP", package="com.other"))
    assert a.type == "launch_app" and a.cold is True and a.package == PKG
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("CONV")).type == "wait"  # unknown: one wait
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("CONV")).type == "done"  # any non-obstacle app screen


def test_navigate_home_always_cold_starts_first(store):
    lst = register(store, "LIST", home=True)
    conv = register(store, "CONV")
    store.record_transition(conv, lst, "g", RecipeStep(type="back"))
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    assert nr.next_step(o("LIST")).type == "launch_app"  # home = cold start
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST")).type == "done"
    nr2 = atlas.navigate_home("d", PKG)
    assert nr2.next_step(o("CONV")).type == "launch_app"  # never the back edge


def test_navigate_home_dismisses_startup_popup_then_done(store):
    register(store, "LIST")
    pop = register(store, "POPUP", obstacle=True)
    dismiss_policy(store, pop)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    assert nr.next_step(o("CONV")).type == "launch_app"
    nr.report(Outcome(ok=True))
    a = nr.next_step(o("POPUP"))  # a startup popup after the cold start
    assert a.type == "back" and a.reason.endswith("obstacle step 1/1")
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST")).type == "done"
    assert types(store, nr.id) == ["launch_app", "back", "done"]
    assert nav.requests == []


def test_navigate_home_dismisses_other_package_obstacle_after_cold_start(store):
    register(store, "LIST")
    pop = register(store, "POPUP", package="com.android.permission", obstacle=True)
    dismiss_policy(store, pop)
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    assert nr.next_step(o("CONV")).type == "launch_app"  # the one cold launch
    nr.report(Outcome(ok=True))
    a = nr.next_step(o("POPUP", package="com.android.permission"))
    assert a.type == "back" and a.reason.endswith("obstacle step 1/1")
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST")).type == "done"
    assert types(store, nr.id) == ["launch_app", "back", "done"]


def test_navigate_home_cold_launch_only_once_then_fails_in_another_app(store):
    atlas, _ = nav_atlas(store, loop_threshold=3)
    nr = atlas.navigate_home("d", PKG)
    other = o("POPUP", package="com.other")
    assert nr.next_step(other).type == "launch_app"
    nr.report(Outcome(ok=True))
    assert nr.next_step(other).type == "wait"  # the app may still be starting
    nr.report(Outcome(ok=True))
    assert nr.next_step(other).type == "wait"
    nr.report(Outcome(ok=True))
    failed = nr.next_step(other)
    assert failed.type == "failed" and failed.reason == "home not reached"
    assert nr.status == "failed"
    assert types(store, nr.id).count("launch_app") == 1


def test_navigate_home_still_an_obstacle_fails(store):
    pop = register(store, "POPUP", obstacle=True)  # no dismissal recipe known
    atlas, _ = nav_atlas(store, loop_threshold=2)
    nr = atlas.navigate_home("d", PKG)
    assert nr.next_step(o("CONV")).type == "launch_app"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("POPUP")).type == "wait"
    nr.report(Outcome(ok=True))
    failed = nr.next_step(o("POPUP"))
    assert failed.type == "failed" and failed.reason == "home not reached"
    assert pop


def test_navigate_home_never_serves_a_non_dismissal_obstacle_recipe(store):
    pop = register(store, "POPUP", obstacle=True)
    typing = RecipeStep(type="type_text", rel_point=(0.5, 0.5), text_template="x")
    dismiss_policy(store, pop, typing)
    atlas, _ = nav_atlas(store, loop_threshold=2)
    nr = atlas.navigate_home("d", PKG)
    nr.next_step(o("CONV"))
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("POPUP")).type == "wait"


def test_navigate_home_unknown_screen_waits_once_then_done(store):
    """A splash or a delayed popup may follow the cold start: one wait first."""
    pop = register(store, "POPUP", obstacle=True)
    dismiss_policy(store, pop)
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    nr.next_step(o("CONV"))
    nr.report(Outcome(ok=True))
    w = nr.next_step(o("LIST"))  # unknown: maybe a splash
    assert w.type == "wait"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("POPUP")).type == "back"  # the delayed popup
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST")).type == "done"  # waited once already
    assert types(store, nr.id) == ["launch_app", "wait", "back", "done"]

    nr2 = atlas.navigate_home("d", PKG)
    nr2.next_step(o("CONV"))
    nr2.report(Outcome(ok=True))
    assert nr2.next_step(o("LIST")).type == "wait"
    nr2.report(Outcome(ok=True))
    assert nr2.next_step(o("LIST")).type == "done"


def test_navigate_home_known_screen_is_done_at_once(store):
    register(store, "LIST")
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    nr.next_step(o("CONV"))
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST")).type == "done"


def test_navigate_home_loading_after_cold_launch_waits_bounded(store):
    from helpers import obs_raw

    atlas, _ = nav_atlas(store, max_steps=4)
    nr = atlas.navigate_home("d", PKG)
    assert nr.next_step(obs_raw("loading.xml", package=PKG)).type == "launch_app"
    nr.report(Outcome(ok=True))
    for name in ("loading.xml", "broken_empty.txt", "loading.xml"):
        a = nr.next_step(obs_raw(name, package=PKG))
        assert a.type == "wait"
        nr.report(Outcome(ok=True))
    failed = nr.next_step(obs_raw("loading.xml", package=PKG))
    assert failed.type == "failed" and failed.reason == "max_steps"


def test_plain_navigate_never_cold_launches(store):
    lst = register(store, "LIST", home=True)
    register(store, "CONV")
    atlas, _ = nav_atlas(store)
    a = atlas.navigate("d", lst).next_step(o("CONV"))
    assert a.type == "failed" and "no known path" in a.reason


# ---- cold launch in recipes --------------------------------------------------------


def test_action_and_step_cold_default_false():
    assert Action(type="launch_app", package="p", source="atlas").cold is False
    assert RecipeStep(type="launch_app", package="p").cold is False


def test_step_action_carries_cold(store):
    ob = o("LIST")
    ctx_fp = serve.fingerprint(parse_dump(ob.ui_dump), ob, 3)
    from adb_atlas.engine.state import ObsContext

    ctx = ObsContext(
        obs=ob, root=parse_dump(ob.ui_dump), fp=ctx_fp, screen=None, state=""
    )
    step = RecipeStep(type="launch_app", package=PKG, cold=True)
    a = serve.step_action(step, None, ctx, {}, "atlas", "r")
    assert a.cold is True


def test_transition_hash_ignores_default_cold(store):
    from adb_atlas.knowledge.store import _action_hash

    warm = RecipeStep(type="launch_app", package=PKG)
    legacy = '{"type": "launch_app", "package": "com.test.home"}'
    assert _action_hash(warm) == _action_hash(RecipeStep.model_validate_json(legacy))
    assert _action_hash(RecipeStep(type="launch_app", package=PKG, cold=True)) != (
        _action_hash(warm)
    )
    import hashlib
    import json

    # fields added later (task 22 adjust) are left out too when unset
    old = warm.model_dump(mode="json", exclude={"need", "cold", "adjust"})
    expected = hashlib.sha256(
        json.dumps(old, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    assert _action_hash(warm) == expected  # same hash as before task 18


# ---- review round 1: never on obstacle / instance screens ---------------------------


def instance_policy(store, screen_id: int) -> None:
    store.save_policy(
        scope="goal",
        goal="Envoyer {message} à {contact}",
        screen_id=screen_id,
        recipe=[RecipeStep(type="back")],
        instance_templates=["{contact}"],
    )


def flagging_answer(name: str):
    r = resp(name, actions=[AiAction(type="back")])
    r.is_app_home = True
    return r


def test_stored_obstacle_screen_is_never_flagged(atlas_factory, store):
    sid = register(store, "POPUP", obstacle=True)
    nav = FakeNavigator([flagging_answer("Popup")])  # AI forgets it is a popup
    atlas_factory(nav).start_run("d", "G", {}).next_step(o("POPUP"))
    assert nav.requests  # the AI was asked
    assert store.get_screen(sid).is_home is False


def test_instance_screen_is_never_flagged(atlas_factory, store):
    sid = register(store, "CONV")
    instance_policy(store, sid)
    nav = FakeNavigator([flagging_answer("Conversation")])
    atlas_factory(nav).start_run("d", "Autre but", {}).next_step(o("CONV"))
    assert nav.requests
    assert store.get_screen(sid).is_home is False


def test_existing_flag_on_instance_screen_is_ignored(store):
    lst = register(store, "LIST")
    conv = register(store, "CONV", home=True)  # flagged before it became instance
    atlas, _ = nav_atlas(store)
    assert atlas.home_screen(PKG) == conv
    instance_policy(store, conv)
    assert atlas.home_screen(PKG) == lst  # falls back to the old rule
    nr = atlas.navigate_home("d", PKG)
    a = nr.next_step(o("CONV"))
    assert a.type == "launch_app" and a.cold  # not "done" on the conversation
    from adb_atlas.web.tree import build_tree

    screens, transitions = store.app_graph(PKG)
    fx = store.goal_side_effect_steps(PKG)
    roots = build_tree(screens, transitions, instance_screens=fx.instance_screens)
    assert roots[0].screen_id == lst
