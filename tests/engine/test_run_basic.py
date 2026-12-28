import io

import pytest
from helpers import ai_tap, ai_type, idx_of, obs, obs_raw, png, resp
from PIL import Image

from adb_atlas import (
    Atlas,
    AtlasConfig,
    File,
    Outcome,
    RunFinishedError,
    Secret,
)
from adb_atlas.ai.schema import AiAction, NavigatorError
from adb_atlas.testing import FakeNavigator

MESSAGING = "com.google.android.apps.messaging"
GOAL = "Envoyer {message} à {contact}"
FAB = idx_of("messages_list_3.xml", rid="start_chat_fab")
EDIT = idx_of("conversation_empty.xml", rid="compose_message_text")
SEND = idx_of("conversation_empty.xml", rid="send_message_button_icon")
LATER = idx_of("popup_rate_app.xml", rid="button2")


def conversation_resp(**kw):
    return resp(
        "Conversation",
        actions=[ai_type(EDIT, "{message}", field_role="corps"), ai_tap(SEND)],
        **kw,
    )


# ---- brief tests -----------------------------------------------------------------


def test_unknown_screen_asks_ai_then_replays_without_ai(atlas_factory):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    atlas = atlas_factory(nav)
    r1 = atlas.start_run("d1", GOAL, {"contact": "Paul", "message": "Salut"})
    a = r1.next_step(obs("messages_list_3.xml"))
    assert a.type == "tap" and a.source == "ai"
    assert a.target.selector.resource_id.endswith("start_chat_fab")
    r1.report(Outcome(ok=True))
    r1.finish("aborted")  # executed and confirmed: replayable (spec §5.4)
    r2 = atlas.start_run("d2", GOAL, {"contact": "Marie", "message": "Yo"})
    b = r2.next_step(obs("messages_list_30.xml"))  # different list length, same screen
    assert b.source == "atlas" and len(nav.requests) == 1
    assert b.target.selector.resource_id.endswith("start_chat_fab")
    assert b.confidence == 1.0 and a.confidence == 0.8


def test_recipe_served_one_action_at_a_time(atlas_factory):
    nav = FakeNavigator(
        [conversation_resp(goal_reached=True), resp("Conversation", goal_reached=True)]
    )
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "Salut à toi"})
    a1 = run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    assert a1.type == "type_text" and a1.text == "Salut à toi"
    a2 = run.next_step(obs("conversation_filled.xml"))  # same screen, state changed
    run.report(Outcome(ok=True))
    assert a2.type == "tap" and len(nav.requests) == 1
    assert a2.target.selector.resource_id.endswith("send_message_button_icon")
    done = run.next_step(obs("conversation_empty.xml"))  # the AI verifies the goal
    assert done.type == "done" and run.status == "done" and len(nav.requests) == 2


def test_popup_mid_recipe_is_global_obstacle(atlas_factory, store):
    nav = FakeNavigator(
        [
            conversation_resp(),
            resp("Noter l'app", actions=[ai_tap(LATER)], is_obstacle=True),
        ]
    )
    atlas = atlas_factory(nav)
    run = atlas.start_run("d", GOAL, {"contact": "Paul", "message": "Salut"})
    assert run.next_step(obs("conversation_empty.xml")).type == "type_text"
    run.report(Outcome(ok=True))
    popup = run.next_step(obs("popup_rate_app.xml"))  # recipe unfinished, popup shows
    assert popup.source == "ai" and popup.type == "tap"
    assert popup.target.selector.resource_id == "android:id/button2"
    assert len(nav.requests) == 2
    detail = store.screen_detail(popup.screen_id)
    assert detail["policies"][0]["scope"] == "global"
    assert detail["policies"][0]["goal"] is None
    run.report(Outcome(ok=True))
    run.finish("aborted")

    other = atlas.start_run("d2", "Poster {photo}", {"photo": File(path="/tmp/a.jpg")})
    second_goal_action = other.next_step(obs("popup_rate_app.xml"))
    assert second_goal_action.source == "atlas" and second_goal_action.type == "tap"
    assert len(nav.requests) == 2


def test_invalid_dump_returns_wait_and_stores_nothing(atlas_factory, store):
    run = atlas_factory(FakeNavigator([])).start_run("d", "G", {})
    assert run.next_step(obs_raw("broken_null.txt")).type == "wait"
    assert run.next_step(obs_raw("broken_empty.txt")).type == "wait"
    assert store.list_apps() == []
    assert run.status == "running"


def test_loading_returns_wait(atlas_factory, store):
    run = atlas_factory(FakeNavigator([])).start_run("d", "G", {})
    a = run.next_step(obs("loading.xml"))
    assert a.type == "wait" and a.source == "atlas"
    assert store.list_apps() == []


def test_transition_recorded(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)]), conversation_resp()])
    run = atlas_factory(nav).start_run("d", GOAL, {"contact": "Paul", "message": "Hi"})
    tap = run.next_step(obs("messages_list_3.xml"))
    run.report(Outcome(ok=True))
    typed = run.next_step(obs("conversation_empty.xml"))
    assert typed.type == "type_text"
    screens, transitions = store.app_graph(MESSAGING)
    assert len(screens) == 2
    assert len(transitions) == 1
    t = transitions[0]
    assert t["from_screen"] == tap.screen_id and t["to_screen"] == typed.screen_id
    assert t["goal"] == GOAL and t["action"]["type"] == "tap"


# ---- AI decisions ----------------------------------------------------------------


def test_ai_loading_returns_wait_without_storing(atlas_factory, store):
    nav = FakeNavigator([resp(is_loading=True)])
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "wait" and a.source == "ai"
    assert store.list_apps() == []


def test_impossible_goal_fails_run(atlas_factory):
    nav = FakeNavigator([resp(impossible_reason="pas de contact")])
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "failed" and a.source == "ai" and "pas de contact" in a.reason
    assert run.status == "failed"


def test_goal_reached_without_actions_marks_last_policy(atlas_factory, store):
    nav = FakeNavigator(
        [resp("Liste", actions=[ai_tap(FAB)]), resp("Conversation", goal_reached=True)]
    )
    run = atlas_factory(nav).start_run("d", "G", {})
    tap = run.next_step(obs("messages_list_3.xml"))
    run.report(Outcome(ok=True))
    done = run.next_step(obs("conversation_empty.xml"))
    assert done.type == "done" and done.source == "ai" and run.status == "done"
    policies = store.screen_detail(tap.screen_id)["policies"]
    assert policies[0]["completes_goal"] is True


def test_goal_reached_with_actions_is_not_completing_yet(atlas_factory, store):
    nav = FakeNavigator([conversation_resp(goal_reached=True)])
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "x y"})
    a = run.next_step(obs("conversation_empty.xml"))
    policy = store.screen_detail(a.screen_id)["policies"][0]
    # learned only once the resulting screen proves the goal reached
    assert policy["completes_goal"] is False and policy["scope"] == "goal"
    assert policy["recipe"][0]["text_template"] == "{message}"


def test_invalid_element_index_retries_once(atlas_factory):
    nav = FakeNavigator(
        [resp("Liste", actions=[ai_tap(999)]), resp("Liste", actions=[ai_tap(FAB)])]
    )
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "tap" and a.source == "ai"
    assert nav.requests[1].hint == "invalid element index"


def test_invalid_element_index_twice_fails(atlas_factory):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(999)])] * 2)
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "failed" and run.status == "failed"
    assert len(nav.requests) == 2


def test_navigator_error_fails_run(atlas_factory):
    def boom(req):
        raise NavigatorError("quota exceeded")

    run = atlas_factory(FakeNavigator(boom)).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "failed" and "quota exceeded" in a.reason
    assert run.status == "failed"


def test_request_content(atlas_factory):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)]), conversation_resp()])
    variables = {
        "contact": "Paul",
        "message": "Salut",
        "code": Secret("4242"),
        "photo": File(path="/tmp/plage.jpg", mime="image/jpeg"),
    }
    shot = png()
    run = atlas_factory(nav).start_run("d", GOAL, variables)
    run.next_step(obs("messages_list_3.xml", screenshot=shot))
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_empty.xml"))
    first, second = nav.requests
    assert first.goal == GOAL and first.screenshot == shot and first.hint is None
    by_name = {v.name: v for v in first.variables}
    assert by_name["contact"].kind == "text" and by_name["contact"].value == "Paul"
    assert by_name["code"].kind == "secret" and by_name["code"].value is None
    assert (
        by_name["photo"].kind == "file"
        and by_name["photo"].value == "plage.jpg (image/jpeg)"
    )
    assert any("start_chat_fab" in line for line in first.elements)
    assert first.history == [] and first.previous_screen is None
    assert second.previous_screen == "Liste"
    assert second.history == ['Liste: tap "Discuter | Démarrer une discussion"']


def test_history_keeps_last_ten(atlas_factory):
    nav = FakeNavigator(lambda req: resp("Écran", actions=[AiAction(type="back")]))
    # loop_threshold=1 forces an AI call on every observation
    run = atlas_factory(nav, max_steps=50, loop_threshold=1).start_run("d", "G", {})
    pages = ["messages_list_3.xml", "conversation_empty.xml"]
    for i in range(13):
        assert run.next_step(obs(pages[i % 2])).type == "back"
    assert len(nav.requests) == 13
    assert len(nav.requests[-1].history) == 10
    assert nav.requests[-1].history[-1] == "Écran: back"


# ---- selectors -------------------------------------------------------------------


def _row_policy_runs(atlas_factory, second_answer):
    paul = idx_of("messages_list_3.xml", text="Paul")
    answers = [resp("Liste", actions=[ai_tap(paul)])]
    nav = FakeNavigator(answers + ([second_answer] if second_answer else []))
    atlas = atlas_factory(nav)
    r1 = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Paul"})
    a = r1.next_step(obs("messages_list_3.xml"))
    assert a.target.selector.text == "{contact}"
    r1.report(Outcome(ok=True))
    r1.finish("aborted")
    r2 = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Julien"})
    return nav, a, r2


def test_templated_selector_replays_for_other_contact(atlas_factory):
    nav, _, r2 = _row_policy_runs(atlas_factory, None)
    b = r2.next_step(obs("messages_list_3.xml"))  # "Julien" is on screen
    assert b.source == "atlas" and len(nav.requests) == 1
    assert b.target.bounds == (180, 760, 800, 820)


def test_selector_not_found_asks_ai_and_merges(atlas_factory, store):
    icon = idx_of("messages_list_3.xml", rid="conversation_icon")
    nav, a, _ = _row_policy_runs(atlas_factory, resp("Liste", actions=[ai_tap(icon)]))
    atlas = atlas_factory(nav)
    r3 = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Zoé"})  # not on screen
    b = r3.next_step(obs("messages_list_3.xml"))
    assert nav.requests[-1].hint == "selector not found"
    assert b.source == "ai" and b.type == "tap"
    assert b.target.selector.resource_id.endswith("conversation_icon")
    policies = store.screen_detail(a.screen_id)["policies"]
    assert len(policies) == 1  # updated in place, not replaced
    selectors = policies[0]["recipe"][0]["selectors"]
    assert len(selectors) == 2 and selectors[0]["text"] == "{contact}"


def test_selector_not_found_other_shape_replaces_policy(atlas_factory, store):
    nav, a, _ = _row_policy_runs(
        atlas_factory,
        resp("Liste", actions=[AiAction(type="back"), ai_tap(FAB)]),
    )
    r3 = atlas_factory(nav).start_run("d", "Ouvrir {contact}", {"contact": "Zoé"})
    b = r3.next_step(obs("messages_list_3.xml"))
    assert b.type == "back" and b.source == "ai"
    policies = store.screen_detail(a.screen_id)["policies"]
    assert [p["active"] for p in policies] == [False, True]
    assert len(policies[1]["recipe"]) == 2


# ---- recipe interruption, reports, failures --------------------------------------


def test_report_failure_marks_step_and_drops_recipe(atlas_factory, store):
    nav = FakeNavigator([conversation_resp(), conversation_resp()])
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=False, error="element gone"))
    steps = store.run_steps(run.id)
    assert steps[0]["executed"] is False and steps[0]["outcome_error"] == "element gone"
    a = run.next_step(obs("conversation_empty.xml"))
    # the failed policy is never blindly replayed on this screen: the AI decides
    assert a.type == "type_text" and a.source == "ai"
    assert nav.requests[-1].hint == "execution failed: element gone"


def test_report_ok_marks_executed(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run = atlas_factory(nav).start_run("d", "G", {})
    run.next_step(obs("messages_list_3.xml"))
    run.report(Outcome(ok=True))
    assert store.run_steps(run.id)[0]["executed"] is True


def test_unchanged_screen_drops_recipe_and_counts_failure(atlas_factory, store):
    nav = FakeNavigator([conversation_resp(), conversation_resp()])
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    a = run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    b = run.next_step(obs("conversation_empty.xml"))  # nothing typed: same state
    assert b.type == "type_text" and b.source == "ai"  # restarted by the AI
    assert nav.requests[-1].hint == "screen unchanged"
    policy = store.screen_detail(a.screen_id)["policies"][0]
    assert policy["failure"] == 1


def test_screen_change_mid_recipe_drops_it(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)]), conversation_resp()])
    atlas = atlas_factory(nav)
    learn = atlas.start_run("d", "G {message}", {"message": "ab"})
    learn.next_step(obs("messages_list_3.xml"))  # list policy learned
    learn.report(Outcome(ok=True))
    learn.finish("aborted")
    run = atlas.start_run("d", "G {message}", {"message": "ab"})
    typed = run.next_step(obs("conversation_empty.xml"))
    a = run.next_step(obs("messages_list_3.xml"))  # conversation recipe unfinished
    # dropped: the list policy replays (no AI call, no "send" step attempted)
    assert a.source == "atlas" and a.type == "tap"
    assert a.target.selector.resource_id.endswith("start_chat_fab")
    assert len(nav.requests) == 2
    conv_policy = store.screen_detail(typed.screen_id)["policies"][0]
    assert conv_policy["failure"] == 0 and conv_policy["active"] is True


def test_max_steps_fails(atlas_factory):
    run = atlas_factory(FakeNavigator([]), max_steps=2).start_run("d", "G", {})
    assert run.next_step(obs("loading.xml")).type == "wait"
    assert run.next_step(obs("loading.xml")).type == "wait"
    a = run.next_step(obs("loading.xml"))
    assert a.type == "failed" and a.reason == "max_steps" and run.status == "failed"


# ---- run records -----------------------------------------------------------------


def test_steps_recorded_with_masked_secret(atlas_factory, store):
    nav = FakeNavigator(
        [resp("Conversation", actions=[ai_type(EDIT, "Code {code}"), ai_tap(SEND)])]
    )
    run = atlas_factory(nav).start_run("d", "Code {code}", {"code": Secret("987654")})
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.text == "Code 987654"
    step = store.run_steps(run.id)[0]
    assert step["action"]["text"] == "***"
    assert step["source"] == "ai" and step["recipe_pos"] == 0
    assert step["policy_id"] is not None and step["screen_id"] == a.screen_id


def test_start_run_records_masked_variables(atlas_factory, store):
    atlas = atlas_factory(FakeNavigator([]))
    run = atlas.start_run(
        "dev",
        "G",
        {"a": "texte", "b": Secret("s3cr3t"), "c": File(path="/x/y/plage.jpg")},
    )
    [row] = store.recent_runs()
    assert (
        row["id"] == run.id and row["device_id"] == "dev" and row["status"] == "running"
    )
    assert row["variables"] == {"a": "texte", "b": "***", "c": {"file": "plage.jpg"}}
    assert run.status == "running"


def test_thumbnail_is_small_jpeg(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml", screenshot=png()))
    thumb = store.thumbnail(a.screen_id)
    with Image.open(io.BytesIO(thumb)) as img:
        assert img.format == "JPEG" and max(img.size) <= 360


def test_bad_screenshot_gives_no_thumbnail(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml", screenshot=b"not an image"))
    assert a.type == "tap" and store.thumbnail(a.screen_id) is None


def test_finish_and_calls_after_finish(atlas_factory, store):
    run = atlas_factory(FakeNavigator([])).start_run("d", "G", {})
    run.finish("aborted")
    assert run.status == "aborted"
    assert store.recent_runs()[0]["status"] == "aborted"
    with pytest.raises(RunFinishedError):
        run.next_step(obs("loading.xml"))
    with pytest.raises(RunFinishedError):
        run.report(Outcome(ok=True))


def test_atlas_requires_model_or_navigator(store):
    # checked when a goal run starts (graph navigation needs no AI), before any row
    atlas = Atlas(AtlasConfig(db_url=store.db_url), store=store)
    with pytest.raises(ValueError, match="model is required"):
        atlas.start_run("d", "G", {})
    assert store.recent_runs() == []


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("ATLAS_DB_URL", "sqlite://")
    monkeypatch.setenv("ATLAS_MODEL", "mistral/mistral-large-latest")
    monkeypatch.setenv("ATLAS_VISION", "0")
    cfg = AtlasConfig.from_env()
    assert cfg.db_url == "sqlite://" and cfg.model == "mistral/mistral-large-latest"
    assert cfg.vision is False and cfg.max_steps == 30
