"""Device profile in runs, installed apps for the AI, closed-list queries (§5.10)."""

from helpers import ai_tap, idx_of, obs, resp
from sqlalchemy import select
from test_run_learning import search_obs

from adb_atlas import Outcome
from adb_atlas.ai.prompt import build_messages
from adb_atlas.ai.schema import AiAction
from adb_atlas.contract import AppInfo, DeviceInfo
from adb_atlas.engine.discover import REWORDED_HINT
from adb_atlas.knowledge.models import Policy, RunStep, Transition
from adb_atlas.testing import FakeNavigator

GOAL = "Envoyer {message} à {contact}"
VARS = {"contact": "Paul", "message": "Salut"}
FAB = idx_of("messages_list_3.xml", rid="start_chat_fab")
LIST = "messages_list_3.xml"


def apps(*packages: str) -> list[AppInfo]:
    return [AppInfo(package=p) for p in packages]


def launch(pkg: str) -> AiAction:
    return AiAction(type="launch_app", package=pkg)


def query(kind: str) -> AiAction:
    return AiAction(type="query", query=kind)


def _all(store, model):
    with store._sessions() as s:
        return list(s.scalars(select(model)))


# ---- device profile from the observation ------------------------------------------


def test_observation_device_info_is_stored_before_deciding(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    info = DeviceInfo(model="Redmi 9A", apps=apps("com.b", "com.a"))
    run.next_step(obs(LIST, device_info=info))
    d = store.get_device("d1")
    assert d["model"] == "Redmi 9A" and d["app_count"] == 2
    assert nav.requests[0].installed_apps == ["com.a", "com.b"]  # sorted, packages


def test_unknown_apps_are_none_in_request(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    run.next_step(obs(LIST))
    assert nav.requests[0].installed_apps is None
    assert store.get_device("d1") is None


def test_installed_apps_capped_with_note(atlas_factory, store):
    store.upsert_device(
        "d1", DeviceInfo(apps=apps(*(f"com.app{i:03d}" for i in range(350))))
    )
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    atlas_factory(nav).start_run("d1", GOAL, VARS).next_step(obs(LIST))
    req = nav.requests[0]
    assert len(req.installed_apps) == 300 and req.installed_apps[0] == "com.app000"
    assert req.installed_apps_omitted == 50
    text = build_messages(req, vision=False)[1]["content"]
    assert "50 more" in text and "com.app299" in text and "com.app300" not in text


# ---- launch_app validated against the known list -------------------------------------


def test_launch_app_not_installed_retries_with_hint(atlas_factory, store):
    store.upsert_device("d1", DeviceInfo(apps=apps("com.a", "com.b")))
    nav = FakeNavigator(
        [resp("Liste", actions=[launch("com.nope")]), resp("Liste", [launch("com.a")])]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    a = run.next_step(obs(LIST))
    assert (a.type, a.package, a.source) == ("launch_app", "com.a", "ai")
    assert nav.requests[1].hint == "package not installed: com.nope"


def test_launch_app_twice_not_installed_fails(atlas_factory, store):
    store.upsert_device("d1", DeviceInfo(apps=apps("com.a")))
    nav = FakeNavigator(
        [resp("Liste", actions=[launch("com.x")]), resp("Liste", [launch("com.y")])]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    a = run.next_step(obs(LIST))
    assert a.type == "failed" and a.reason.startswith("package not installed")
    assert run.status == "failed"
    assert not [p for p in _all(store, Policy) if p.recipe]  # nothing learned


def test_launch_app_allowed_when_list_unknown_or_empty(atlas_factory, store):
    store.upsert_device("d2", DeviceInfo(apps=[]))
    for device in ("d1", "d2"):
        nav = FakeNavigator([resp("Liste", actions=[launch("com.any")])])
        goal = f"Ouvrir sur {device}"  # no replay of the other device's policy
        a = atlas_factory(nav).start_run(device, goal, VARS).next_step(obs(LIST))
        assert (a.type, a.package) == ("launch_app", "com.any")
        assert len(nav.requests) == 1


# ---- query ------------------------------------------------------------------------


def test_query_answered_updates_profile_and_reaches_next_request(atlas_factory, store):
    nav = FakeNavigator(
        [
            # mixed with another step: only the query is kept
            resp("Liste", actions=[query("installed_apps"), ai_tap(FAB)]),
            resp("Liste", actions=[launch("com.a")]),
            resp("Conversation", goal_reached=True),
        ]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    q = run.next_step(obs(LIST))
    assert (q.type, q.query, q.source) == ("query", "installed_apps", "ai")
    assert q.screen_id is not None
    run.report(
        Outcome(ok=True, data={"apps": [{"package": "com.a", "version": "1.0"}]})
    )
    assert store.get_device("d1")["apps"] == [{"package": "com.a", "version": "1.0"}]
    a = run.next_step(obs(LIST))
    assert (a.type, a.package) == ("launch_app", "com.a")
    req = nav.requests[1]
    assert req.installed_apps == ["com.a"]
    assert req.query_result["query"] == "installed_apps"
    assert any("query installed_apps" in h for h in req.history)
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_empty.xml"))
    assert nav.requests[2].query_result is None  # used once


def test_query_device_info_and_current_app(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[query("device_info")]),
            resp("Liste", actions=[query("current_app")]),
            resp("Liste", actions=[ai_tap(FAB)]),
        ]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    run.next_step(obs(LIST))
    run.report(Outcome(ok=True, data={"model": "Pixel", "screen_size": [1080, 2400]}))
    assert store.get_device("d1")["model"] == "Pixel"
    run.next_step(obs(LIST))
    assert nav.requests[1].query_result == {
        "query": "device_info",
        "result": {"model": "Pixel", "screen_size": [1080, 2400]},
    }
    run.report(Outcome(ok=True, data={"package": "com.x", "activity": ".Main"}))
    run.next_step(obs(LIST))
    assert nav.requests[2].query_result["result"]["package"] == "com.x"
    assert store.get_device("d1")["apps"] is None  # current_app: no profile change


def test_query_never_stored_in_policies_or_transitions(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[query("installed_apps")]),
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", goal_reached=True),
        ]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    run.next_step(obs(LIST))
    run.report(Outcome(ok=True, data={"apps": []}))
    run.next_step(obs(LIST))
    run.report(Outcome(ok=True))
    assert run.next_step(obs("conversation_empty.xml")).type == "done"
    for p in _all(store, Policy):
        assert all(step["type"] != "query" for step in p.recipe)
    for t in _all(store, Transition):
        assert t.action["type"] != "query"
    [q_row] = [s for s in _all(store, RunStep) if s.action["type"] == "query"]
    assert q_row.policy_id is None and q_row.executed is True


def test_query_failure_is_told_to_the_ai_without_penalty(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[query("installed_apps")]),
            resp("Liste", actions=[ai_tap(FAB)]),
        ]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    run.next_step(obs(LIST))
    run.report(Outcome(ok=False, error="adb gone"))
    run.next_step(obs(LIST))
    req = nav.requests[1]
    assert req.query_result == {
        "query": "installed_apps",
        "error": "query failed: adb gone",
    }
    assert req.hint is None
    assert all(p.failure == 0 for p in _all(store, Policy))
    assert store.get_device("d1") is None


def test_unreported_query_is_told_as_failed(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[query("current_app")]),
            resp("Liste", actions=[ai_tap(FAB)]),
        ]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    run.next_step(obs(LIST))
    run.next_step(obs(LIST))  # caller skipped report()
    assert nav.requests[1].query_result["error"].startswith("query failed")


def test_queries_do_not_count_as_a_loop(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[query("current_app")]),
            resp("Liste", actions=[query("device_info")]),
            resp("Liste", actions=[query("installed_apps")]),
            resp("Liste", actions=[ai_tap(FAB)]),
        ]
    )
    run = atlas_factory(nav, loop_threshold=3).start_run("d1", GOAL, VARS)
    for _ in range(3):
        assert run.next_step(obs(LIST)).type == "query"
        run.report(Outcome(ok=True, data={"package": "p"}))
    assert run.next_step(obs(LIST)).type == "tap"
    assert all(r.hint != "loop" for r in nav.requests)


def test_query_during_extension_resumes_the_extension(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp(
                "Recherche",
                actions=[
                    AiAction(
                        type="type_text", element_index=1, text_template="{contact}"
                    )
                ],
            ),
            resp("Recherche", actions=[query("current_app")]),
            resp("Recherche", actions=[ai_tap(2)]),
        ]
    )
    run = atlas_factory(nav).start_run("d", "Ouvrir {contact}", {"contact": "Paul"})
    typed = run.next_step(search_obs("", "Récent : Marie"))
    run.report(Outcome(ok=True))
    q = run.next_step(search_obs("Paul", "Paul"))
    assert q.type == "query" and nav.requests[1].hint == REWORDED_HINT
    run.report(Outcome(ok=True, data={"package": "com.example.chat"}))
    tap = run.next_step(search_obs("Paul", "Paul"))
    assert tap.type == "tap" and nav.requests[2].hint == REWORDED_HINT
    assert nav.requests[2].query_result is not None
    [policy] = store.screen_detail(typed.screen_id)["policies"]
    assert [s["type"] for s in policy["recipe"]] == ["type_text", "tap"]


def test_navigation_stores_device_info(store):
    from adb_atlas import Atlas, AtlasConfig

    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    atlas = Atlas(AtlasConfig(db_url=store.db_url), navigator=nav, store=store)
    run = atlas.start_run("d0", GOAL, VARS)
    first = run.next_step(obs(LIST))
    run.finish("aborted")
    navigation = atlas.navigate("d9", first.screen_id)
    action = navigation.next_step(obs(LIST, device_info=DeviceInfo(model="N")))
    assert action.type == "done"
    assert store.get_device("d9")["model"] == "N"


def test_navigation_never_replays_a_query():
    from adb_atlas.engine.navigate import usable
    from adb_atlas.engine.serve import DISMISS_TYPES
    from adb_atlas.recipe import RecipeStep

    assert not usable(RecipeStep(type="query"), {})
    assert "query" not in DISMISS_TYPES


# ---- review round 1: bounded queries, answers in history, more modes -----------------

PAUL = idx_of(LIST, text="Paul")


def test_ai_that_always_queries_ends_fast_without_penalty(atlas_factory, store):
    nav = FakeNavigator(lambda req: resp("Liste", actions=[query("current_app")]))
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    actions = []
    for _ in range(30):
        a = run.next_step(obs(LIST))
        actions.append(a)
        if a.type in ("done", "failed"):
            break
        run.report(Outcome(ok=True, data={"package": "com.x", "activity": ".Main"}))
    assert actions[-1].type == "failed" and run.status == "failed"
    assert "query limit" in actions[-1].reason
    assert len(nav.requests) == 3  # query, repeat, retry with the hint
    assert nav.requests[2].hint.startswith("query limit reached / already answered")
    assert all(p.failure == 0 for p in _all(store, Policy))


def test_query_repeat_retry_then_acts(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[query("installed_apps")]),
            resp("Liste", actions=[query("installed_apps")]),  # repeat: refused
            resp("Liste", actions=[ai_tap(FAB)]),
        ]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    run.next_step(obs(LIST))
    run.report(Outcome(ok=True, data={"apps": [{"package": "a"}, {"package": "b"}]}))
    a = run.next_step(obs(LIST))
    assert a.type == "tap"
    assert any("query installed_apps → 2 apps" in h for h in nav.requests[1].history)


def test_query_counter_resets_on_a_new_screen(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[query("current_app")]),
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[query("current_app")]),  # new visit: ok
        ]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    run.next_step(obs(LIST))
    run.report(Outcome(ok=True, data={"package": "com.x", "activity": ".Main"}))
    run.next_step(obs(LIST))
    run.report(Outcome(ok=True))
    assert run.next_step(obs("conversation_empty.xml")).type == "query"


def test_two_queries_of_different_kinds_in_a_row(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[query("current_app")]),
            resp("Liste", actions=[query("device_info")]),
            resp("Liste", actions=[ai_tap(FAB)]),
        ]
    )
    run = atlas_factory(nav).start_run("d1", GOAL, VARS)
    assert run.next_step(obs(LIST)).query == "current_app"
    run.report(Outcome(ok=True, data={"package": "com.x", "activity": ".Main"}))
    assert run.next_step(obs(LIST)).query == "device_info"
    run.report(Outcome(ok=False, error="boom " * 50))
    assert run.next_step(obs(LIST)).type == "tap"
    history = nav.requests[2].history
    assert any("query current_app → com.x/.Main" in h for h in history)
    failed = next(h for h in history if "query device_info" in h)
    assert "failed" in failed and len(failed) < 140  # bounded


def test_query_during_repair_resumes_the_repair(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(PAUL)]),
            resp("Liste", actions=[query("current_app")]),
            resp("Liste", actions=[AiAction(type="tap", rel_point=(0.5, 0.2))]),
        ]
    )
    atlas = atlas_factory(nav)
    r1 = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Paul"})
    r1.next_step(obs(LIST))
    r1.report(Outcome(ok=True))
    r1.finish("aborted")
    run = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Zoé"})
    q = run.next_step(obs(LIST))  # selector {contact}=Zoé not found → repair
    assert q.type == "query" and nav.requests[1].hint == "selector not found"
    run.report(Outcome(ok=True, data={"package": "p", "activity": ".A"}))
    a = run.next_step(obs(LIST))
    assert a.type == "tap" and a.target.rel_point == (0.5, 0.2)
    assert nav.requests[2].hint == "selector not found"
    assert nav.requests[2].query_result is not None


def test_query_while_awaiting_terminal_never_replays(atlas_factory, store):
    edit = idx_of("conversation_empty.xml", rid="compose_message_text")
    send = idx_of("conversation_empty.xml", rid="send_message_button_icon")
    recipe = [
        AiAction(type="type_text", element_index=edit, text_template="{message}"),
        ai_tap(send),
    ]
    nav = FakeNavigator(
        [
            resp("Conversation", actions=recipe, goal_reached=True),
            resp("Conversation", actions=[query("current_app")]),
            resp("Conversation", goal_reached=True),
        ]
    )
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "Salut"})
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    q = run.next_step(obs("conversation_empty.xml"))  # goal check → AI queries
    assert q.type == "query"
    assert nav.requests[1].hint.startswith("the steps meant to reach the goal")
    run.report(Outcome(ok=True, data={"package": "p", "activity": ".A"}))
    done = run.next_step(obs("conversation_empty.xml"))
    assert done.type == "done" and len(nav.requests) == 3  # asked, never replayed
    assert nav.requests[2].hint.startswith("the steps meant to reach the goal")


def test_policy_launching_a_missing_app_is_not_replayed(atlas_factory, store):
    nav = FakeNavigator(
        [resp("Liste", actions=[launch("com.gone")]), resp("Liste", [ai_tap(FAB)])]
    )
    atlas = atlas_factory(nav)
    r1 = atlas.start_run("d1", GOAL, VARS)  # d1: list unknown, learned freely
    r1.next_step(obs(LIST))
    r1.finish("aborted")
    store.upsert_device("d2", DeviceInfo(apps=apps("com.a")))
    a = atlas.start_run("d2", GOAL, VARS).next_step(obs(LIST))
    assert (a.type, a.source) == ("tap", "ai")  # the AI was asked instead
    assert all(p.failure == 0 for p in _all(store, Policy))
