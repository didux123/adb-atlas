"""Graph navigation: reach a known screen by following recorded transitions, no AI."""

import pytest
from helpers import ai_tap, idx_of, obs, read_fixture, resp
from sqlalchemy import func, select

from adb_atlas import Atlas, AtlasConfig, NavigationRun, Outcome, RunFinishedError
from adb_atlas.contract import Selector
from adb_atlas.engine import serve
from adb_atlas.knowledge.models import Policy, Screen, Transition
from adb_atlas.recipe import RecipeStep
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.screen.selector import build_selector, question
from adb_atlas.testing import FakeNavigator

MESSAGING = "com.google.android.apps.messaging"
GOAL = "Envoyer {message} à {contact}"
FAB = idx_of("messages_list_3.xml", rid="start_chat_fab")

PKG = "com.test.nav"
FIXTURE = {
    "A": "messages_list_3.xml",
    "B": "conversation_empty.xml",
    "C": "popup_rate_app.xml",
    "D": "compose_no_ids.xml",
}
BACK = RecipeStep(type="back")


def o(key: str):
    return obs(FIXTURE[key], package=PKG)


def register(store, key: str, *, is_obstacle: bool = False) -> int:
    ob = o(key)
    fp = serve.fingerprint(parse_dump(ob.ui_dump), ob, 3)
    return store.upsert_screen(
        fp,
        PKG,
        None,
        name=f"Screen {key}",
        description=f"description of {key}",
        is_obstacle=is_obstacle,
        thumbnail=None,
        elements=[],
        locale=None,
        app_version=None,
    ).id


def tap_on(key: str, rid: str) -> RecipeStep:
    root = parse_dump(read_fixture(FIXTURE[key]))
    node = next(n for n in iter_nodes(root) if n.resource_id.endswith(rid))
    selector = build_selector(node, {}, None)
    selector.question = question(node, root, {}, o(key).screen_size, popup=True)
    return RecipeStep(type="tap", selectors=[selector])


def nav_atlas(store, **config) -> tuple[Atlas, FakeNavigator]:
    nav = FakeNavigator([])
    cfg = AtlasConfig(db_url=store.db_url, **config)
    return Atlas(cfg, navigator=nav, store=store), nav


@pytest.fixture
def abc(store):
    ids = {k: register(store, k) for k in "ABCD"}
    return ids


def counts(store) -> dict[str, int]:
    with store.engine.connect() as conn:
        return {
            m.__tablename__: conn.scalar(select(func.count()).select_from(m))
            for m in (Policy, Transition, Screen)
        }


# ---- brief tests -----------------------------------------------------------------


def test_navigate_home_after_goal(atlas_factory, store):
    learn = FakeNavigator(
        [resp("Liste", actions=[ai_tap(FAB)]), resp("Conversation", goal_reached=True)]
    )
    run = atlas_factory(learn).start_run(
        "d", GOAL, {"contact": "Paul", "message": "Yo"}
    )
    assert run.next_step(obs("messages_list_3.xml")).type == "tap"
    run.report(Outcome(ok=True))
    assert run.next_step(obs("conversation_empty.xml")).type == "done"
    screens, _ = store.app_graph(MESSAGING)
    by_name = {s.name: s.id for s in screens}
    store.record_transition(by_name["Conversation"], by_name["Liste"], "other", BACK)

    atlas, nav = nav_atlas(store)
    home = atlas.home_screen(MESSAGING)
    assert home == by_name["Liste"]
    nr = atlas.navigate("d", home)
    a = nr.next_step(obs("conversation_empty.xml"))
    assert a.type == "back" and a.source == "atlas"
    nr.report(Outcome(ok=True))
    done = nr.next_step(obs("messages_list_3.xml"))
    assert done.type == "done" and nr.status == "done"
    assert nav.requests == []
    row = next(r for r in store.recent_runs() if r["id"] == nr.id)
    assert row["goal"] == f"navigate:{home}" and row["status"] == "done"
    steps = store.run_steps(nr.id)
    assert [s["action"]["type"] for s in steps] == ["back", "done"]
    assert all(s["source"] == "atlas" for s in steps)


def test_navigate_multi_hop_shortest_path(store, abc):
    store.record_transition(abc["A"], abc["B"], "g", tap_on("A", "start_chat_fab"))
    store.record_transition(
        abc["B"], abc["C"], "g", tap_on("B", "send_message_button_icon")
    )
    store.record_transition(abc["A"], abc["C"], "g", tap_on("A", "search_box"))
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["C"])
    a = nr.next_step(o("A"))
    assert a.type == "tap" and a.target.selector.resource_id.endswith("search_box")
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("C")).type == "done"
    assert nav.requests == []


def test_navigate_prefers_most_frequent_parallel_edge(store, abc):
    store.record_transition(abc["A"], abc["C"], "g", tap_on("A", "search_box"))
    for _ in range(3):
        store.record_transition(abc["A"], abc["C"], "g", tap_on("A", "start_chat_fab"))
    atlas, nav = nav_atlas(store)
    a = atlas.navigate("d", abc["C"]).next_step(o("A"))
    assert a.target.selector.resource_id.endswith("start_chat_fab")
    assert nav.requests == []


def test_navigate_skips_type_text_and_unprovided_templates(store, abc):
    typing = RecipeStep(
        type="type_text",
        selectors=[tap_on("B", "compose_message_text").selectors[0]],
        text_template="{message}",
    )
    store.record_transition(abc["A"], abc["C"], "g", typing)
    templated = RecipeStep(type="tap", selectors=[Selector(text="{contact}")])
    store.record_transition(abc["A"], abc["D"], "g", templated)
    store.record_transition(abc["D"], abc["C"], "g", BACK)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["C"], {"message": "hi"})
    a = nr.next_step(o("A"))
    assert a.type == "failed" and nr.status == "failed"
    assert a.reason == "no known path from Screen A to Screen C"
    assert nav.requests == []


def test_navigate_uses_template_when_variable_provided(store, abc):
    templated = RecipeStep(type="tap", selectors=[Selector(text="{who}")])
    store.record_transition(abc["A"], abc["C"], "g", templated)
    atlas, nav = nav_atlas(store)
    a = atlas.navigate("d", abc["C"], {"who": "Discuter"}).next_step(o("A"))
    assert a.type == "tap" and a.target.bounds is not None
    assert nav.requests == []


def test_navigate_unknown_screen_fails_without_ai(store, abc):
    store.record_transition(abc["A"], abc["C"], "g", BACK)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["C"])
    a = nr.next_step(obs("game_sparse.xml"))
    assert a.type == "failed" and a.reason == "unknown screen: no AI in navigation"
    assert nr.status == "failed" and nav.requests == []
    with pytest.raises(RunFinishedError):
        nr.next_step(o("A"))


def test_navigate_replans_after_unexpected_screen(store, abc):
    store.record_transition(abc["A"], abc["B"], "g", tap_on("A", "start_chat_fab"))
    store.record_transition(
        abc["B"], abc["C"], "g", tap_on("B", "send_message_button_icon")
    )
    store.record_transition(abc["D"], abc["C"], "g", BACK)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["C"])
    assert nr.next_step(o("A")).type == "tap"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("D")).type == "back"  # landed elsewhere: re-planned
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("C")).type == "done"
    assert nav.requests == []


def test_navigate_unresolvable_selector_tries_other_edge(store, abc):
    ghost = RecipeStep(type="tap", selectors=[Selector(resource_id="x:id/ghost")])
    store.record_transition(abc["A"], abc["C"], "g", ghost)
    store.record_transition(abc["A"], abc["B"], "g", tap_on("A", "start_chat_fab"))
    store.record_transition(abc["B"], abc["C"], "g", BACK)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["C"])
    a = nr.next_step(o("A"))
    assert a.type == "tap" and a.target.selector.resource_id.endswith("start_chat_fab")
    nr.report(Outcome(ok=True))
    nr.next_step(o("B"))
    nr.report(Outcome(ok=True))
    # back on A: the ghost edge stays dropped for this navigation
    again = nr.next_step(o("A"))
    assert again.target.selector.resource_id.endswith("start_chat_fab")
    assert nav.requests == []


def test_navigate_unresolvable_only_edge_fails(store, abc):
    ghost = RecipeStep(type="tap", selectors=[Selector(resource_id="x:id/ghost")])
    store.record_transition(abc["A"], abc["C"], "g", ghost)
    atlas, nav = nav_atlas(store)
    a = atlas.navigate("d", abc["C"]).next_step(o("A"))
    assert a.type == "failed" and "no known path" in a.reason
    assert nav.requests == []


def test_navigate_stuck_fails(store, abc):
    # each ineffective edge is dropped, but the screen never changes
    store.record_transition(abc["A"], abc["C"], "g", tap_on("A", "start_chat_fab"))
    store.record_transition(abc["A"], abc["C"], "g", tap_on("A", "search_box"))
    store.record_transition(abc["A"], abc["C"], "g", BACK)
    atlas, nav = nav_atlas(store, loop_threshold=3)
    nr = atlas.navigate("d", abc["C"])
    assert nr.next_step(o("A")).type == "tap"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("A")).type in ("tap", "back")
    nr.report(Outcome(ok=True))
    a = nr.next_step(o("A"))
    assert a.type == "failed" and a.reason == "navigation stuck"
    assert nav.requests == []


def test_ineffective_edge_dropped_alternative_used(store, abc):
    for _ in range(2):  # preferred: most frequent
        store.record_transition(abc["A"], abc["C"], "g", tap_on("A", "search_box"))
    store.record_transition(abc["A"], abc["B"], "g", tap_on("A", "start_chat_fab"))
    store.record_transition(abc["B"], abc["C"], "g", BACK)
    atlas, nav = nav_atlas(store, loop_threshold=3)
    nr = atlas.navigate("d", abc["C"])
    a = nr.next_step(o("A"))
    assert a.target.selector.resource_id.endswith("search_box")
    nr.report(Outcome(ok=True))
    b = nr.next_step(o("A"))  # nothing changed: that edge is dropped
    assert b.type == "tap" and b.target.selector.resource_id.endswith("start_chat_fab")
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("B")).type == "back"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("C")).type == "done"
    assert nav.requests == []


def test_target_reached_on_last_allowed_step(store, abc):
    store.record_transition(abc["A"], abc["C"], "g", BACK)
    atlas, nav = nav_atlas(store, max_steps=1)
    nr = atlas.navigate("d", abc["C"])
    assert nr.next_step(o("A")).type == "back"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("C")).type == "done" and nr.status == "done"
    assert nav.requests == []


# ---- side-effecting goal edges are never followed ---------------------------------


def _post_goal(store, ids, *, completes=True, terminal=True, typed=True):
    """Goal on B (compose): [type message,] tap send → C (posted)."""
    send = tap_on("B", "send_message_button_icon")
    recipe = [send]
    if typed:
        typing = RecipeStep(
            type="type_text",
            selectors=tap_on("B", "compose_message_text").selectors,
            text_template="{message}",
        )
        recipe = [typing, send]
    policy = store.save_policy(
        scope="goal",
        goal="Poster {message}",
        screen_id=ids["B"],
        recipe=recipe,
        completes_goal=completes,
    )
    if terminal:
        store.set_terminal_screen(policy.id, ids["C"])
    store.record_transition(
        ids["A"], ids["B"], "Poster {message}", tap_on("A", "start_chat_fab")
    )
    store.record_transition(ids["B"], ids["C"], "Poster {message}", send)
    store.record_transition(ids["C"], ids["A"], "other", BACK)
    return policy


def test_navigate_never_replays_goal_final_tap(store, abc):
    _post_goal(store, abc)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["A"])
    a = nr.next_step(o("B"))  # post failed on compose, caller goes home
    assert a.type == "failed" and a.reason == "no known path from Screen B to Screen A"
    assert nav.requests == []


def test_navigate_uses_back_edge_instead_of_goal_tap(store, abc):
    _post_goal(store, abc)
    store.record_transition(abc["B"], abc["A"], "other", BACK)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["A"])
    assert nr.next_step(o("B")).type == "back"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("A")).type == "done"
    assert nav.requests == []


def test_rule1_applies_to_inactive_policy(store, abc):
    from sqlalchemy import update

    policy = _post_goal(store, abc, terminal=False, typed=False)  # rule 1 only
    with store.engine.begin() as conn:
        conn.execute(update(Policy).where(Policy.id == policy.id).values(active=False))
    atlas, nav = nav_atlas(store)
    a = atlas.navigate("d", abc["A"]).next_step(o("B"))
    assert a.type == "failed" and "no known path" in a.reason
    assert nav.requests == []


def test_rule2_edge_into_terminal_excluded_but_back_allowed(store, abc):
    # goal on D whose terminal is C; edges B → C are not that recipe's steps
    policy = store.save_policy(
        scope="goal", goal="g2", screen_id=abc["D"], recipe=[BACK]
    )
    store.set_terminal_screen(policy.id, abc["C"])
    store.record_transition(
        abc["B"], abc["C"], "x", tap_on("B", "send_message_button_icon")
    )
    store.record_transition(abc["C"], abc["A"], "x", BACK)
    atlas, nav = nav_atlas(store)
    a = atlas.navigate("d", abc["A"]).next_step(o("B"))
    assert a.type == "failed" and "no known path" in a.reason
    store.record_transition(abc["B"], abc["C"], "x", BACK)
    nr = atlas.navigate("d", abc["A"])
    assert nr.next_step(o("B")).type == "back"
    assert nav.requests == []


def test_rule3_form_submit_excluded(store, abc):
    _post_goal(store, abc, completes=False, terminal=False)  # rule 3 only
    atlas, nav = nav_atlas(store)
    a = atlas.navigate("d", abc["A"]).next_step(o("B"))
    assert a.type == "failed" and "no known path" in a.reason
    assert nav.requests == []


def test_goal_side_effect_steps_is_read_only(store, abc):
    _post_goal(store, abc)
    before = counts(store)
    fx = store.goal_side_effect_steps(PKG)
    assert abc["C"] in fx.terminals and fx.final and fx.submits
    assert store.goal_side_effect_steps("com.none").terminals == frozenset()
    assert counts(store) == before


def test_navigate_max_steps_fails(store, abc):
    store.record_transition(abc["A"], abc["C"], "g", tap_on("A", "start_chat_fab"))
    atlas, nav = nav_atlas(store, max_steps=1, loop_threshold=10)
    nr = atlas.navigate("d", abc["C"])
    nr.next_step(o("A"))
    a = nr.next_step(o("A"))
    assert a.type == "failed" and a.reason == "max_steps"
    assert nav.requests == []


def test_navigate_waits_on_loading_and_invalid_dump(store, abc):
    from helpers import obs_raw

    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["C"])
    assert nr.next_step(obs_raw("loading.xml")).type == "wait"
    assert nr.next_step(obs_raw("broken_empty.txt")).type == "wait"
    assert nr.next_step(o("C")).type == "done"
    assert nav.requests == []


def test_navigation_writes_no_policies_or_transitions(store, abc):
    store.record_transition(abc["A"], abc["B"], "g", tap_on("A", "start_chat_fab"))
    store.record_transition(abc["B"], abc["C"], "g", BACK)
    before = counts(store)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["C"])
    nr.next_step(o("A"))
    nr.report(Outcome(ok=True))
    nr.next_step(o("B"))
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("C")).type == "done"
    assert counts(store) == before
    assert len(store.run_steps(nr.id)) == 3
    assert nav.requests == []


def test_report_failure_drops_edge(store, abc):
    store.record_transition(abc["A"], abc["C"], "g", tap_on("A", "search_box"))
    store.record_transition(abc["A"], abc["B"], "g", tap_on("A", "start_chat_fab"))
    store.record_transition(abc["B"], abc["C"], "g", BACK)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["C"])
    nr.next_step(o("A"))
    nr.report(Outcome(ok=False, error="tap refused"))
    a = nr.next_step(o("A"))
    assert a.target.selector.resource_id.endswith("start_chat_fab")
    steps = store.run_steps(nr.id)
    assert steps[0]["executed"] is False and steps[0]["outcome_error"] == "tap refused"
    assert nav.requests == []


def test_global_obstacle_served_from_policy(store):
    abc = {"A": register(store, "A"), "B": register(store, "B")}
    abc["C"] = register(store, "C", is_obstacle=True)
    obstacle = store.save_policy(
        scope="global",
        goal=None,
        screen_id=abc["C"],
        recipe=[tap_on("C", "button2")],
    )
    store.confirm_policies([obstacle.id])  # proven (spec §5.4)
    store.record_transition(abc["B"], abc["A"], "g", BACK)
    atlas, nav = nav_atlas(store)
    nr = atlas.navigate("d", abc["A"])
    a = nr.next_step(o("C"))
    assert a.type == "tap" and a.target.selector.resource_id.endswith("button2")
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("B")).type == "back"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("A")).type == "done"
    assert nav.requests == []


def test_finish_semantics(store, abc):
    atlas, _ = nav_atlas(store)
    nr = atlas.navigate("d", abc["C"])
    assert isinstance(nr, NavigationRun) and nr.status == "running"
    nr.finish("aborted")
    nr.finish("aborted")  # repeating is a no-op
    with pytest.raises(RunFinishedError):
        nr.finish("done")
    with pytest.raises(RunFinishedError):
        nr.report(Outcome(ok=True))
    assert store.recent_runs()[0]["status"] == "aborted"


def test_navigate_unknown_target_raises(store):
    atlas, _ = nav_atlas(store)
    with pytest.raises(ValueError, match="unknown screen"):
        atlas.navigate("d", 999)


def test_navigation_without_any_navigator(store, abc, monkeypatch):
    import adb_atlas.atlas as atlas_mod

    def boom(*a, **kw):
        raise AssertionError("a navigator was instantiated")

    monkeypatch.setattr(atlas_mod, "LiteLLMNavigator", boom)
    store.record_transition(abc["A"], abc["C"], "g", BACK)
    atlas = Atlas(AtlasConfig(db_url=store.db_url, model="x/y"), store=store)
    nr = atlas.navigate("d", abc["C"])
    assert nr.next_step(o("A")).type == "back"
    nr.report(Outcome(ok=True))
    assert nr.next_step(o("C")).type == "done"
    bare = Atlas(AtlasConfig(db_url=store.db_url), store=store)  # no model at all
    assert bare.navigate("d", abc["C"]).next_step(o("C")).type == "done"
    with pytest.raises(ValueError, match="model is required"):
        bare.start_run("d", "G", {})


# ---- home_screen / find_screens --------------------------------------------------


def test_home_screen_rules(store, abc):
    atlas, _ = nav_atlas(store)
    assert atlas.home_screen(PKG) == abc["A"]  # lowest id without launch_app
    launch = RecipeStep(type="launch_app", package=PKG)
    store.record_transition(abc["D"], abc["B"], "g", launch)
    assert atlas.home_screen(PKG) == abc["B"]
    assert atlas.home_screen("com.none") is None


def test_find_screens(store, abc):
    atlas, _ = nav_atlas(store)
    assert [s.id for s in atlas.find_screens(PKG)] == [abc[k] for k in "ABCD"]
    assert [s.id for s in atlas.find_screens(PKG, "screen b")] == [abc["B"]]
    assert [s.id for s in atlas.find_screens(PKG, "OF C")] == [abc["C"]]
    assert atlas.find_screens(PKG, "nothing") == []


# ---- instance-specific screens (task 15) ------------------------------------------


@pytest.mark.parametrize("templates", [["{contact}"], []])
def test_navigate_excludes_edges_into_instance_screens(store, abc, templates):
    """No variables in graph navigation: the recipe screen of a policy specific
    to a variable instance is never entered; its terminal screen (e.g. the app's
    home list after a send) stays reachable (task 16)."""
    policy = store.save_policy(
        scope="goal",
        goal="Envoyer {message} à {contact}",
        screen_id=abc["B"],
        recipe=[BACK],
        instance_templates=templates,
    )
    store.set_terminal_screen(policy.id, abc["C"])
    fab = tap_on("A", "start_chat_fab")
    store.record_transition(abc["A"], abc["B"], "x", fab)
    store.record_transition(abc["D"], abc["C"], "x", BACK)
    fx = store.goal_side_effect_steps(PKG)
    assert fx.instance_screens == (frozenset({abc["B"]}) if templates else frozenset())
    atlas, nav = nav_atlas(store)
    a = atlas.navigate("d", abc["B"]).next_step(o("A"))
    b = atlas.navigate("d", abc["C"]).next_step(o("D"))
    if templates:
        assert a.type == "failed" and "no known path" in a.reason
    else:
        assert a.type == "tap"
    assert b.type == "back"  # into the terminal screen: allowed either way
    assert nav.requests == []
