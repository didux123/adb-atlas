"""Task 18: a reliable app home screen (AI flag, cold launch, navigate home)."""

import pytest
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


# ---- navigate home ----------------------------------------------------------------


def test_navigate_home_from_conversation_without_back_edge_cold_launches(store):
    lst = register(store, "LIST", home=True)
    register(store, "CONV")
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    assert nr.target_screen_id == lst
    a = nr.next_step(o("CONV"))
    assert a.type == "launch_app" and a.package == PKG and a.cold is True
    assert a.source == "atlas"
    nr.report(Outcome(ok=True))
    done = nr.next_step(o("LIST"))
    assert done.type == "done" and nr.status == "done"
    assert nav.requests == []
    steps = store.run_steps(nr.id)
    assert [s["action"]["type"] for s in steps] == ["launch_app", "done"]
    assert steps[0]["action"]["cold"] is True  # masked action keeps it


def test_navigate_home_with_back_edge_goes_back(store):
    lst = register(store, "LIST", home=True)
    conv = register(store, "CONV")
    store.record_transition(conv, lst, "g", RecipeStep(type="back"))
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    a = nr.next_step(o("CONV"))
    assert a.type == "back" and a.cold is False
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST")).type == "done"


def test_navigate_home_already_there(store):
    register(store, "LIST", home=True)
    atlas, _ = nav_atlas(store)
    assert atlas.navigate_home("d", PKG).next_step(o("LIST")).type == "done"


def test_navigate_home_cold_launches_from_unknown_or_other_app(store):
    register(store, "LIST", home=True)
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    a = nr.next_step(o("CONV"))  # never seen
    assert a.type == "launch_app" and a.cold is True
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST")).type == "done"

    register(store, "POPUP", package="com.other")
    nr2 = atlas.navigate_home("d", PKG)
    a2 = nr2.next_step(o("POPUP", package="com.other"))
    assert a2.type == "launch_app" and a2.cold is True and a2.package == PKG


def test_navigate_home_cold_launch_only_once(store):
    register(store, "LIST", home=True)
    register(store, "CONV")
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    assert nr.next_step(o("CONV")).type == "launch_app"
    nr.report(Outcome(ok=True))
    failed = nr.next_step(o("CONV"))  # the app resumed anyway
    assert failed.type == "failed" and failed.reason == "home not reached"
    assert nr.status == "failed"


def test_navigate_home_after_cold_launch_unknown_screen_fails(store):
    register(store, "LIST", home=True)
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    assert nr.next_step(o("CONV")).type == "launch_app"
    nr.report(Outcome(ok=True))
    failed = nr.next_step(o("CONV"))
    assert failed.type == "failed" and failed.reason == "home not reached"


def test_navigate_home_after_cold_launch_may_follow_the_graph(store):
    lst = register(store, "LIST", home=True)
    conv = register(store, "CONV")
    popup = register(store, "POPUP")
    store.record_transition(popup, lst, "g", RecipeStep(type="back"))
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    assert nr.next_step(o("CONV")).type == "launch_app"
    nr.report(Outcome(ok=True))
    a = nr.next_step(o("POPUP"))  # e.g. a start popup after a cold start
    assert a.type == "back"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("LIST")).type == "done"
    assert conv  # (registered, no edge)


def test_navigate_home_without_known_screen_raises(store):
    atlas, _ = nav_atlas(store)
    with pytest.raises(ValueError, match="no known screen"):
        atlas.navigate_home("d", "com.none")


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

    old = warm.model_dump(mode="json", exclude={"need", "cold"})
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


def test_home_navigation_dismisses_other_package_obstacle_before_cold_launch(store):
    lst = register(store, "LIST", home=True)
    register(store, "CONV")
    pop = register(store, "POPUP", package="com.android.permission", obstacle=True)
    policy = store.save_policy(
        scope="global",
        goal=None,
        screen_id=pop,
        recipe=[RecipeStep(type="back")],
    )
    store.confirm_policies([policy.id])
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate_home("d", PKG)
    assert nr.next_step(o("CONV")).type == "launch_app"  # the one cold launch
    nr.report(Outcome(ok=True))
    a = nr.next_step(o("POPUP", package="com.android.permission"))
    assert a.type == "back" and a.reason.endswith("obstacle step 1/1")
    nr.report(Outcome(ok=True))
    done = nr.next_step(o("LIST"))
    assert done.type == "done" and nr.target_screen_id == lst
    types = [s["action"]["type"] for s in store.run_steps(nr.id)]
    assert types == ["launch_app", "back", "done"]
