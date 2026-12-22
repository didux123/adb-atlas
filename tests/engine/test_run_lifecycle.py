"""Task 8: failures, finish semantics, limits, variables, files and secrets."""

import json

import pytest
from helpers import ai_tap, ai_type, idx_of, obs, read_fixture, resp
from sqlalchemy import text

from adb_atlas import File, Observation, Outcome, RunFinishedError, Secret
from adb_atlas.ai.schema import AiAction
from adb_atlas.contract import MissingVariable
from adb_atlas.engine.discover import GOAL_CHECK_HINT
from adb_atlas.recipe import RecipeStep
from adb_atlas.testing import FakeNavigator

MESSAGING = "com.google.android.apps.messaging"
FAB = idx_of("messages_list_3.xml", rid="start_chat_fab")
EDIT = idx_of("conversation_empty.xml", rid="compose_message_text")
SEND = idx_of("conversation_empty.xml", rid="send_message_button_icon")
SECRET = "987654"


def list_resp():
    return resp("Liste", actions=[ai_tap(FAB)])


def conversation_resp(**kw):
    return resp(
        "Conversation", actions=[ai_type(EDIT, "{message}"), ai_tap(SEND)], **kw
    )


def policy(store, screen_id, i=-1):
    return store.screen_detail(screen_id)["policies"][i]


def dump_all_tables(engine) -> str:
    """Every row and column of every table of the SQLite database, as text."""
    out = []
    with engine.connect() as conn:
        names = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table'")
        ).scalars()
        for name in list(names):
            for row in conn.execute(text(f'SELECT * FROM "{name}"')):
                out.append(" | ".join(str(v) for v in row))
    return "\n".join(out)


def push_resp(var="photo"):
    return resp("Liste", actions=[AiAction(type="push_file", file_var=var)])


# ---- failures --------------------------------------------------------------------


def test_report_failure_counts_policy_failure(atlas_factory, store):
    nav = FakeNavigator([list_resp()])
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    run.report(Outcome(ok=False, error="adb"))
    assert policy(store, a.screen_id)["failure"] == 1


def test_report_failure_and_unchanged_screen_count_once(atlas_factory, store):
    nav = FakeNavigator([list_resp(), list_resp()])
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    run.report(Outcome(ok=False, error="adb"))
    run.next_step(obs("messages_list_3.xml"))  # same screen: not a 2nd failure
    assert policy(store, a.screen_id, 0)["failure"] == 1  # the first policy


def test_two_execution_failures_force_ai(atlas_factory, store):
    nav = FakeNavigator([list_resp(), list_resp()])
    atlas = atlas_factory(nav)
    learn = atlas.start_run("d", "G", {})
    a = learn.next_step(obs("messages_list_3.xml"))
    learn.report(Outcome(ok=True))
    learn.finish("aborted")
    # proven twice, so it survives its first failure (success > recent failures)
    store.confirm_policies([policy(store, a.screen_id)["id"]])
    for _ in range(2):
        run = atlas.start_run("d", "G", {})
        b = run.next_step(obs("messages_list_3.xml"))
        assert b.source == "atlas"
        run.report(Outcome(ok=False, error="tap failed"))
        run.finish("aborted")
    assert policy(store, a.screen_id)["active"] is False
    run = atlas.start_run("d", "G", {})
    c = run.next_step(obs("messages_list_3.xml"))
    assert c.source == "ai" and len(nav.requests) == 2


def test_unchanged_screen_counts_as_failure(atlas_factory, store):
    nav = FakeNavigator([list_resp(), list_resp()])
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    run.report(Outcome(ok=True))
    run.next_step(obs("messages_list_3.xml"))
    assert policy(store, a.screen_id, 0)["failure"] == 1  # the first policy


# ---- finish semantics ------------------------------------------------------------


def _list_then_conversation(atlas_factory):
    nav = FakeNavigator([list_resp(), conversation_resp(goal_reached=True)])
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    tap = run.next_step(obs("messages_list_3.xml"))  # p1
    typed = run.next_step(obs("conversation_empty.xml"))  # p1 executed; p2 served
    return run, tap.screen_id, typed.screen_id


def test_aborted_confirms_executed_steps_only(atlas_factory, store):
    run, s1, s2 = _list_then_conversation(atlas_factory)
    run.finish("aborted")
    assert policy(store, s1)["success"] == 1
    assert policy(store, s2)["success"] == 0


def test_aborted_counts_reported_last_step(atlas_factory, store):
    run, s1, s2 = _list_then_conversation(atlas_factory)
    run.report(Outcome(ok=True))
    run.finish("aborted")
    assert policy(store, s1)["success"] == 1 and policy(store, s2)["success"] == 1


def test_done_by_caller_counts_unreported_last_step(atlas_factory, store):
    run, s1, s2 = _list_then_conversation(atlas_factory)
    run.finish("done")  # the caller declares done after executing the last action
    assert policy(store, s1)["success"] == 1
    p2 = policy(store, s2)
    assert p2["success"] == 1 and p2["completes_goal"] is True
    assert policy(store, s1)["completes_goal"] is False


def test_done_by_caller_skips_last_step_reported_failed(atlas_factory, store):
    run, s1, s2 = _list_then_conversation(atlas_factory)
    run.report(Outcome(ok=False, error="adb"))
    run.finish("done")
    assert policy(store, s1)["success"] == 1 and policy(store, s1)["completes_goal"]
    assert policy(store, s2)["success"] == 0


def test_done_by_caller_with_report_confirms_and_marks(atlas_factory, store):
    nav = FakeNavigator([list_resp(), conversation_resp()])
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    tap = run.next_step(obs("messages_list_3.xml"))
    typed = run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    run.finish("done")
    assert policy(store, tap.screen_id)["success"] == 1
    p2 = policy(store, typed.screen_id)
    assert p2["success"] == 1 and p2["completes_goal"] is True
    assert policy(store, tap.screen_id)["completes_goal"] is False


def test_done_never_marks_global_obstacle(atlas_factory, store):
    later = idx_of("popup_rate_app.xml", rid="button2")
    nav = FakeNavigator([resp("Popup", actions=[ai_tap(later)], is_obstacle=True)])
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("popup_rate_app.xml"))
    run.report(Outcome(ok=True))
    run.finish("done")
    p = policy(store, a.screen_id)
    assert p["scope"] == "global" and p["success"] == 1
    assert p["completes_goal"] is False


def test_failed_run_confirms_nothing(atlas_factory, store):
    run, s1, s2 = _list_then_conversation(atlas_factory)
    run.report(Outcome(ok=True))
    run.finish("failed")
    assert policy(store, s1)["success"] == 0 and policy(store, s2)["success"] == 0


def test_failed_from_next_step_confirms_nothing(atlas_factory, store):
    nav = FakeNavigator([list_resp(), resp(impossible_reason="pas de contact")])
    run = atlas_factory(nav).start_run("d", "G", {})
    tap = run.next_step(obs("messages_list_3.xml"))
    assert run.next_step(obs("conversation_empty.xml")).type == "failed"
    assert policy(store, tap.screen_id)["success"] == 0


def test_done_from_next_step_confirms_automatically(atlas_factory, store):
    nav = FakeNavigator(
        [conversation_resp(goal_reached=True), resp("Conversation", goal_reached=True)]
    )
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    a = run.next_step(obs("conversation_empty.xml"))
    run.next_step(obs("conversation_filled.xml"))
    assert run.next_step(obs("conversation_empty.xml")).type == "done"
    assert policy(store, a.screen_id)["success"] == 1


def test_ai_goal_reached_confirms_automatically(atlas_factory, store):
    nav = FakeNavigator([list_resp(), resp("Conversation", goal_reached=True)])
    run = atlas_factory(nav).start_run("d", "G", {})
    tap = run.next_step(obs("messages_list_3.xml"))
    assert run.next_step(obs("conversation_empty.xml")).type == "done"
    p = policy(store, tap.screen_id)
    assert p["success"] == 1 and p["completes_goal"] is True


def test_calls_after_finish_raise(atlas_factory, store):
    nav = FakeNavigator([list_resp()])
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    run.report(Outcome(ok=True))
    run.finish("aborted")
    run.finish("aborted")  # same status: no-op, no second confirmation
    assert policy(store, a.screen_id)["success"] == 1
    with pytest.raises(RunFinishedError):
        run.finish("done")
    with pytest.raises(RunFinishedError):
        run.next_step(obs("messages_list_3.xml"))
    with pytest.raises(RunFinishedError):
        run.report(Outcome(ok=True))
    with pytest.raises(RunFinishedError):
        run.provide({"x": "y"})


def test_finish_after_atlas_done_is_noop(atlas_factory):
    nav = FakeNavigator([resp("Liste", goal_reached=True)])
    run = atlas_factory(nav).start_run("d", "G", {})
    assert run.next_step(obs("messages_list_3.xml")).type == "done"
    run.finish("done")
    with pytest.raises(RunFinishedError):
        run.finish("failed")


# ---- limits ----------------------------------------------------------------------


def test_max_steps(atlas_factory):
    nav = FakeNavigator(lambda req: resp("Écran", actions=[AiAction(type="back")]))
    run = atlas_factory(nav, max_steps=3, loop_threshold=10).start_run("d", "G", {})
    pages = ["messages_list_3.xml", "conversation_empty.xml"]
    actions = [run.next_step(obs(pages[i % 2])) for i in range(4)]
    assert [a.type for a in actions[:3]] == ["back"] * 3
    assert actions[-1].type == "failed" and run.status == "failed"


def test_loop_guard_sends_hint(atlas_factory):
    nav = FakeNavigator([list_resp()] * 3)
    run = atlas_factory(nav).start_run("d", "G", {})
    for _ in range(3):
        run.next_step(obs("messages_list_3.xml"))
    assert nav.requests[-1].hint == "loop"


# ---- variables -------------------------------------------------------------------


def _need_lieu():
    return resp(
        "Liste",
        actions=[
            AiAction(
                type="need_variable",
                missing=MissingVariable(name="lieu", description="lieu requis"),
            )
        ],
    )


def test_need_variable_then_provide(atlas_factory, store):
    nav = FakeNavigator([_need_lieu(), list_resp()])
    run = atlas_factory(nav).start_run("d", "G", {"code": Secret(SECRET)})
    o = obs("messages_list_3.xml")
    a = run.next_step(o)
    assert a.type == "need_variable" and a.missing.name == "lieu"
    assert run.status == "running"
    run.provide({"lieu": "Paris", "pin": Secret("4321")})
    b = run.next_step(o)
    assert len(nav.requests) == 2  # asked again although a policy exists
    assert nav.requests[-1].hint == "variables added"
    assert any(v.name == "lieu" for v in nav.requests[-1].variables)
    assert b.type == "tap"
    stored = store.recent_runs()[0]["variables"]
    assert stored == {"code": "***", "lieu": "Paris", "pin": "***"}


def test_provide_hint_only_applies_to_same_screen(atlas_factory):
    nav = FakeNavigator([_need_lieu(), conversation_resp()])
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    run.next_step(obs("messages_list_3.xml"))
    run.provide({"lieu": "Paris"})
    run.next_step(obs("conversation_empty.xml"))
    assert nav.requests[-1].hint is None


# ---- files -----------------------------------------------------------------------


def test_push_file_gives_local_path(atlas_factory, store):
    nav = FakeNavigator([push_resp()])
    run = atlas_factory(nav).start_run(
        "d", "Poster {photo}", {"photo": File(path="/tmp/plage.jpg")}
    )
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "push_file" and a.file_path == "/tmp/plage.jpg"
    assert a.file_var == "photo"
    step = store.run_steps(run.id)[0]
    assert step["action"]["file_path"] == "plage.jpg"


def test_push_file_unknown_variable_is_asked(atlas_factory, store):
    nav = FakeNavigator([push_resp("photo")])
    run = atlas_factory(nav).start_run("d", "Poster {photo}", {})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "need_variable" and a.missing.kind == "file"
    assert policy(store, a.screen_id)["failure"] == 0
    run.provide({"photo": File(path="/tmp/a.jpg")})
    b = run.next_step(obs("messages_list_3.xml"))
    assert b.type == "push_file" and b.file_path == "/tmp/a.jpg"
    assert len(nav.requests) == 1


def test_push_file_without_file_var_names_problem(atlas_factory, store):
    nav = FakeNavigator([push_resp("photo")])
    atlas = atlas_factory(nav)
    learn = atlas.start_run("d", "P {photo}", {"photo": File(path="/tmp/a.jpg")})
    a = learn.next_step(obs("messages_list_3.xml"))
    learn.report(Outcome(ok=True))
    learn.finish("aborted")
    p = policy(store, a.screen_id)
    recipe = [dict(p["recipe"][0], file_var=None)]
    store.update_policy_recipe(p["id"], [RecipeStep(**recipe[0])])
    run = atlas.start_run("d", "P {photo}", {"photo": File(path="/tmp/a.jpg")})
    b = run.next_step(obs("messages_list_3.xml"))
    assert b.type == "failed" and b.reason == "push_file: no file variable"


def test_no_double_penalty_in_one_next_step(atlas_factory, store):
    # unchanged screen fails the policy, then the AI says impossible: the
    # terminal penalty must not hit the same policy again in that call
    nav = FakeNavigator([list_resp(), resp(impossible_reason="bloqué")])
    run = atlas_factory(nav, max_consecutive_failures=5).start_run("d", "G", {})
    a = run.next_step(obs("messages_list_3.xml"))
    end = run.next_step(obs("messages_list_3.xml"))  # unchanged → AI: impossible
    assert end.type == "failed" and nav.requests[-1].hint == "screen unchanged"
    assert policy(store, a.screen_id)["failure"] == 1


def test_push_file_non_file_variable_fails(atlas_factory):
    nav = FakeNavigator([push_resp("photo")])
    run = atlas_factory(nav).start_run("d", "Poster {photo}", {"photo": "plage"})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "failed" and "photo" in a.reason and run.status == "failed"


def test_replayed_push_file_penalised_only_for_wrong_type(atlas_factory, store):
    nav = FakeNavigator([push_resp("photo")])
    atlas = atlas_factory(nav)
    learn = atlas.start_run("d", "P {photo}", {"photo": File(path="/tmp/a.jpg")})
    a = learn.next_step(obs("messages_list_3.xml"))
    learn.report(Outcome(ok=True))
    learn.finish("aborted")
    missing = atlas.start_run("d", "P {photo}", {})
    need = missing.next_step(obs("messages_list_3.xml"))
    assert need.type == "need_variable" and need.missing.kind == "file"
    assert policy(store, a.screen_id)["failure"] == 0  # caller's problem
    wrong = atlas.start_run("d", "P {photo}", {"photo": "texte"})
    assert wrong.next_step(obs("messages_list_3.xml")).type == "failed"
    assert policy(store, a.screen_id)["failure"] == 1  # stored recipe mismatch
    assert len(nav.requests) == 1


# ---- secrets ---------------------------------------------------------------------


def test_secret_never_stored_or_sent(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Conversation", actions=[ai_type(EDIT, "{code}")]),
            resp("Conversation", actions=[ai_tap(SEND)], goal_reached=True),
        ]
    )
    atlas = atlas_factory(nav)
    run = atlas.start_run("d", "Code {code}", {"code": Secret(SECRET)})
    a = run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    assert a.type == "type_text" and a.text == SECRET
    # the field now shows the secret; the recipe ended → the AI is consulted
    shown = read_fixture("conversation_filled.xml").replace("Bonjour Paul", SECRET)
    b = run.next_step(
        Observation(ui_dump=shown, package=MESSAGING, screen_size=(1080, 2400))
    )
    assert b.type == "tap" and len(nav.requests) == 2
    run.report(Outcome(ok=True))
    run.finish("done")
    assert SECRET not in dump_all_tables(store.engine)
    sent = json.dumps([r.model_dump(mode="json") for r in nav.requests])
    assert SECRET not in sent and "***" in sent


# ---- terminal screen: Atlas decides the goal is reached -------------------------


def _learn_terminal(atlas):
    """Conversation recipe, then the list shows: the AI says the goal is reached."""
    run = atlas.start_run("d", "G {message}", {"message": "ab"})
    typed = run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    sent = run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    assert sent.type == "tap" and run.status == "running"
    done = run.next_step(obs("messages_list_3.xml"))
    return run, typed.screen_id, done


def _terminal_nav(*extra):
    return FakeNavigator(
        [
            conversation_resp(goal_reached=True),
            resp("Liste", goal_reached=True),
            *extra,
        ]
    )


def _replay_until_sent(atlas):
    run = atlas.start_run("d", "G {message}", {"message": "cd"})
    assert run.next_step(obs("conversation_empty.xml")).source == "atlas"
    run.report(Outcome(ok=True))
    assert run.next_step(obs("conversation_filled.xml")).type == "tap"
    run.report(Outcome(ok=True))
    return run


def test_learning_run_verifies_goal_and_records_terminal(atlas_factory, store):
    nav = _terminal_nav()
    run, conv, done = _learn_terminal(atlas_factory(nav))
    assert done.type == "done" and done.source == "ai" and run.status == "done"
    assert len(nav.requests) == 2
    p = policy(store, conv)
    assert p["completes_goal"] is True and p["success"] == 1
    assert p["terminal_screen_id"] == done.screen_id != conv


def test_replay_done_on_terminal_screen_without_ai(atlas_factory):
    nav = _terminal_nav()
    atlas = atlas_factory(nav)
    _learn_terminal(atlas)
    run = _replay_until_sent(atlas)
    done = run.next_step(obs("messages_list_3.xml"))
    assert done.type == "done" and done.source == "atlas" and run.status == "done"
    assert len(nav.requests) == 2  # no AI call in the replay run


def test_replay_popup_instead_of_terminal_is_not_done(atlas_factory, store):
    later = idx_of("popup_rate_app.xml", rid="button2")
    nav = _terminal_nav(resp("Noter", actions=[ai_tap(later)], is_obstacle=True))
    atlas = atlas_factory(nav)
    _learn_terminal(atlas)
    run = _replay_until_sent(atlas)
    popup = run.next_step(obs("popup_rate_app.xml"))
    assert popup.type == "tap" and run.status == "running"
    run.report(Outcome(ok=True))
    done = run.next_step(obs("messages_list_3.xml"))
    assert done.type == "done" and done.source == "atlas"
    assert len(nav.requests) == 3  # only the obstacle was asked


def test_legacy_completing_policy_asks_ai(atlas_factory, store):
    nav = _terminal_nav(resp("Liste", goal_reached=True))
    atlas = atlas_factory(nav)
    _, conv, _ = _learn_terminal(atlas)
    with store.engine.begin() as conn:
        conn.execute(text("UPDATE policies SET terminal_screen_id = NULL"))
    run = _replay_until_sent(atlas)
    done = run.next_step(obs("messages_list_3.xml"))
    assert done.type == "done" and done.source == "ai" and len(nav.requests) == 3
    assert nav.requests[-1].hint is not None and "goal" in nav.requests[-1].hint
    assert policy(store, conv)["terminal_screen_id"] == done.screen_id


# ---- round 2: no blind goal replay while verifying the terminal screen -----------


def _stays_on_conversation(atlas):
    """Replay type+send; after Send the app stays on Conversation (state changes)."""
    run = _replay_until_sent(atlas)
    return run, run.next_step(obs("conversation_empty.xml"))


def test_mismatch_on_own_screen_asks_ai_never_resends(atlas_factory, store):
    nav = _terminal_nav(resp("Conversation", goal_reached=True))
    atlas = atlas_factory(nav)
    _, conv, _ = _learn_terminal(atlas)
    run, a = _stays_on_conversation(atlas)
    assert a.type == "done" and a.source == "ai" and len(nav.requests) == 3
    assert nav.requests[-1].hint.startswith(GOAL_CHECK_HINT)
    served = [s["action"]["type"] for s in store.run_steps(run.id)]
    assert served == ["type_text", "tap", "done"]  # sent once only
    assert policy(store, conv)["terminal_screen_id"] == conv  # terminal updated


def test_goal_check_not_reached_serves_ai_actions_and_unlearns(atlas_factory, store):
    back = resp("Conversation", actions=[AiAction(type="back")])
    nav = _terminal_nav(back)
    atlas = atlas_factory(nav)
    _, conv, _ = _learn_terminal(atlas)
    old = policy(store, conv)
    _, a = _stays_on_conversation(atlas)
    assert a.type == "back" and a.source == "ai" and len(nav.requests) == 3
    detail = {p["id"]: p for p in store.screen_detail(conv)["policies"]}
    assert detail[old["id"]]["completes_goal"] is False
    assert detail[old["id"]]["terminal_screen_id"] is None


def test_unmark_when_ai_actions_are_on_another_screen(atlas_factory, store):
    nav = _terminal_nav(resp("Liste", actions=[ai_tap(FAB)]))
    atlas = atlas_factory(nav)
    _, conv, _ = _learn_terminal(atlas)
    with store.engine.begin() as conn:  # terminal elsewhere than the list
        conn.execute(text("UPDATE policies SET terminal_screen_id = screen_id"))
    run = _replay_until_sent(atlas)
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "tap" and a.source == "ai"
    p = policy(store, conv)
    assert p["completes_goal"] is False and p["terminal_screen_id"] is None


def test_global_obstacle_still_replays_while_verifying(atlas_factory, store):
    later = idx_of("popup_rate_app.xml", rid="button2")
    obstacle = resp("Noter", actions=[ai_tap(later)], is_obstacle=True)
    nav = _terminal_nav(obstacle)
    atlas = atlas_factory(nav)
    _learn_terminal(atlas)
    learn_popup = atlas.start_run("d", "Autre", {})
    learn_popup.next_step(obs("popup_rate_app.xml"))  # global policy learned
    learn_popup.report(Outcome(ok=True))
    learn_popup.finish("aborted")
    run = _replay_until_sent(atlas)
    popup = run.next_step(obs("popup_rate_app.xml"))
    assert popup.type == "tap" and popup.source == "atlas" and len(nav.requests) == 3
    run.report(Outcome(ok=True))
    assert run.next_step(obs("messages_list_3.xml")).type == "done"


def test_goal_check_hint_keeps_loop_hint(atlas_factory):
    nav = FakeNavigator(
        [
            conversation_resp(goal_reached=True),
            resp(is_loading=True),  # the goal check stays pending
            resp(is_loading=True),
        ]
    )
    run = atlas_factory(nav, loop_threshold=2).start_run(
        "d", "G {message}", {"message": "ab"}
    )
    run.next_step(obs("conversation_empty.xml"))
    run.next_step(obs("conversation_filled.xml"))
    run.next_step(obs("conversation_empty.xml"))  # recipe done: goal check
    assert nav.requests[-1].hint == GOAL_CHECK_HINT
    run.next_step(obs("conversation_empty.xml"))  # same screen again: loop
    assert nav.requests[-1].hint == f"{GOAL_CHECK_HINT}; loop"


# ---- round 3: a policy that just failed on a screen is never replayed there -----


def test_completing_last_step_unchanged_asks_ai_once(atlas_factory, store):
    nav = _terminal_nav(resp("Conversation", goal_reached=True))
    atlas = atlas_factory(nav)
    _learn_terminal(atlas)
    run = _replay_until_sent(atlas)
    a = run.next_step(obs("conversation_filled.xml"))  # Send did nothing
    assert len(nav.requests) == 3 and nav.requests[-1].hint == "screen unchanged"
    assert a.type == "done" and a.source == "ai"
    served = [s["action"]["type"] for s in store.run_steps(run.id)]
    assert served == ["type_text", "tap", "done"]  # type not re-served


def test_report_failure_on_replayed_step_goes_to_ai(atlas_factory):
    nav = FakeNavigator([list_resp(), list_resp()])
    atlas = atlas_factory(nav)
    learn = atlas.start_run("d", "G", {})
    learn.next_step(obs("messages_list_3.xml"))
    learn.report(Outcome(ok=True))
    learn.finish("aborted")
    run = atlas.start_run("d", "G", {})
    assert run.next_step(obs("messages_list_3.xml")).source == "atlas"
    run.report(Outcome(ok=False, error="tap refused"))
    b = run.next_step(obs("messages_list_3.xml"))
    assert b.source == "ai" and len(nav.requests) == 2
    assert nav.requests[-1].hint == "execution failed: tap refused"


def test_failed_obstacle_while_expecting_tells_ai(atlas_factory):
    later = idx_of("popup_rate_app.xml", rid="button2")
    obstacle = resp("Noter", actions=[ai_tap(later)], is_obstacle=True)
    nav = _terminal_nav(obstacle, resp("Noter", goal_reached=True))
    atlas = atlas_factory(nav)
    _learn_terminal(atlas)
    learn_popup = atlas.start_run("d", "Autre", {})
    learn_popup.next_step(obs("popup_rate_app.xml"))
    learn_popup.report(Outcome(ok=True))
    learn_popup.finish("aborted")
    run = _replay_until_sent(atlas)
    assert run.next_step(obs("popup_rate_app.xml")).source == "atlas"
    run.report(Outcome(ok=True))
    run.next_step(obs("popup_rate_app.xml"))  # the tap did nothing
    assert len(nav.requests) == 4
    assert nav.requests[-1].hint == f"{GOAL_CHECK_HINT}; screen unchanged"
