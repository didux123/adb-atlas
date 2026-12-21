"""Final review fixes: served recipes, spec replay rule, obstacle variables, hints,
typing progress and scroll-until-visible for literal targets."""

from helpers import ai_tap, ai_type, idx_of, obs, read_fixture, resp

from adb_atlas import Observation, Outcome
from adb_atlas.ai.schema import AiAction
from adb_atlas.contract import Selector
from adb_atlas.engine.discover import (
    ALREADY_SERVED_HINT,
    GOAL_CHECK_HINT,
    QUERY_LIMIT_HINT,
)
from adb_atlas.recipe import RecipeStep
from adb_atlas.testing import FakeNavigator

GOAL = "G {message}"
VARS = {"message": "ab"}
LIST = "messages_list_3.xml"
EMPTY = "conversation_empty.xml"
FILLED = "conversation_filled.xml"
FAB = idx_of(LIST, rid="start_chat_fab")
EDIT = idx_of(EMPTY, rid="compose_message_text")
SEND = idx_of(EMPTY, rid="send_message_button_icon")
LATER = idx_of("popup_rate_app.xml", rid="button2")


def _drive(run, fixtures, **obs_kw):
    """Feed observations until done/failed; returns [(type, source, target rid)]."""
    out = []
    for name in fixtures:
        a = run.next_step(obs(name, **obs_kw))
        rid = a.target.selector.resource_id if a.target and a.target.selector else None
        out.append((a.type, a.source, rid))
        if a.type in ("done", "failed"):
            break
        run.report(Outcome(ok=True))
    return out


def _sends(actions):
    return [a for a in actions if a[0] == "tap" and (a[2] or "").endswith("icon")]


# ---- C1: an executed goal recipe is never blindly re-served in the same run -----


def test_cycle_back_to_list_asks_ai_instead_of_resending(atlas_factory):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[ai_type(EDIT, "{message}"), ai_tap(SEND)]),
            resp("Liste", goal_reached=True),
        ]
    )
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    actions = _drive(run, [LIST, EMPTY, FILLED] * 4)
    assert len(_sends(actions)) == 1
    assert actions[-1][0] == "done" and run.status == "done"
    assert len(nav.requests) == 3
    assert ALREADY_SERVED_HINT in nav.requests[2].hint


def test_cycle_with_stored_policies_sends_once(atlas_factory):
    learn = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[ai_type(EDIT, "{message}"), ai_tap(SEND)]),
        ]
    )
    atlas = atlas_factory(learn)
    first = atlas.start_run("d", GOAL, VARS)
    _drive(first, [LIST, EMPTY, FILLED])
    first.finish("aborted")  # confirmed, no terminal screen learned
    nav = FakeNavigator([resp("Liste", goal_reached=True)])
    atlas = atlas_factory(nav)
    run = atlas.start_run("d", GOAL, VARS)
    actions = _drive(run, [LIST, EMPTY, FILLED] * 4)
    assert [a[1] for a in actions[:3]] == ["atlas"] * 3  # replayed once
    assert len(_sends(actions)) == 1 and actions[-1][0] == "done"
    assert len(nav.requests) == 1
    assert ALREADY_SERVED_HINT in nav.requests[0].hint


def test_extended_recipe_is_not_re_served_after_a_cycle(atlas_factory):
    """Extend path: the appended steps belong to the served recipe too."""
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[ai_type(EDIT, "{message}")]),
            resp("Conversation", actions=[ai_tap(SEND)]),  # extend: what next?
            resp("Liste", actions=[ai_tap(FAB)]),  # list already served: AI again
            resp("Conversation", goal_reached=True),
        ]
    )
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    actions = _drive(run, [LIST, EMPTY, FILLED, LIST, EMPTY, FILLED])
    assert len(_sends(actions)) == 1 and actions[-1][0] == "done"
    assert ALREADY_SERVED_HINT in nav.requests[-1].hint


def test_global_obstacle_stays_replayable_in_the_same_run(atlas_factory):
    nav = FakeNavigator(
        [
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
            resp("Liste", actions=[ai_tap(FAB)]),
        ]
    )
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    actions = _drive(run, ["popup_rate_app.xml", LIST, "popup_rate_app.xml"])
    assert actions[2][:2] == ("tap", "atlas") and len(nav.requests) == 2


# ---- I4: replay only proven policies (spec §5.4) --------------------------------


def _learn_list(atlas, status) -> int:
    run = atlas.start_run("d", GOAL, VARS)
    a = run.next_step(obs(LIST))
    assert a.source == "ai"
    run.report(Outcome(ok=True))
    run.finish(status)
    return a.screen_id


def test_failed_run_policy_is_not_replayed_next_run(atlas_factory, store):
    nav = FakeNavigator(
        [resp("Liste", actions=[ai_tap(FAB)]), resp("Liste", actions=[ai_tap(FAB)])]
    )
    atlas = atlas_factory(nav)
    _learn_list(atlas, "failed")
    run = atlas.start_run("d", GOAL, VARS)
    a = run.next_step(obs(LIST))
    assert a.source == "ai" and len(nav.requests) == 2


def test_aborted_run_confirmed_policy_is_replayed(atlas_factory):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    atlas = atlas_factory(nav)
    _learn_list(atlas, "aborted")
    a = atlas.start_run("d", GOAL, VARS).next_step(obs(LIST))
    assert a.source == "atlas" and len(nav.requests) == 1


def test_policy_with_more_recent_failures_than_successes_is_not_replayed(
    atlas_factory, store
):
    nav = FakeNavigator(
        [resp("Liste", actions=[ai_tap(FAB)]), resp("Liste", actions=[ai_tap(FAB)])]
    )
    atlas = atlas_factory(nav)
    policy = store.get_policy(GOAL, _learn_list(atlas, "aborted"))  # success 1
    store.record_policy_failure(policy.id, 5)  # success 1, consecutive 1
    a = atlas.start_run("d", GOAL, VARS).next_step(obs(LIST))
    assert a.source == "ai"


# ---- M4: an obstacle needing a variable this run lacks goes to the AI -----------


def test_obstacle_with_missing_variable_asks_ai(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
        ]
    )
    atlas = atlas_factory(nav)
    run = atlas.start_run("d", GOAL, VARS)
    screen_id = run.next_step(obs("popup_rate_app.xml")).screen_id
    run.finish("aborted")
    policy = store.save_policy(
        goal=None,
        screen_id=screen_id,
        scope="global",
        recipe=[
            RecipeStep(type="type_text", rel_point=(0.5, 0.5), text_template="{code}")
        ],
    )
    store.confirm_policies([policy.id])
    run = atlas.start_run("d", GOAL, VARS)  # no "code"
    a = run.next_step(obs("popup_rate_app.xml"))
    assert a.type == "tap" and a.source == "ai" and len(nav.requests) == 2


# ---- M2: a refused query keeps the goal-check hint ------------------------------


def test_refused_query_hint_keeps_goal_check_hint(atlas_factory):
    current = AiAction(type="query", query="current_app")
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(FAB)], goal_reached=True),
            resp("Conversation", actions=[current]),
            resp("Conversation", actions=[current]),  # repeat: refused
            resp("Conversation", goal_reached=True),
        ]
    )
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    run.next_step(obs(LIST))
    run.report(Outcome(ok=True))
    assert run.next_step(obs(EMPTY)).type == "query"
    run.report(Outcome(ok=True, data={"package": "x", "activity": ".A"}))
    assert run.next_step(obs(EMPTY)).type == "done"
    hint = nav.requests[3].hint
    assert GOAL_CHECK_HINT in hint and QUERY_LIMIT_HINT in hint


# ---- I3: typing into a field showing its hint is progress -----------------------


def _hint_obs(text: str) -> Observation:
    xml = read_fixture("conversation_hint.xml").replace(' hint="Text message"', "")
    xml = xml.replace('text="Text message"', f'text="{text}"')
    return Observation(
        ui_dump=xml,
        package="com.google.android.apps.messaging",
        screen_size=(1080, 2400),
    )


def test_typing_over_a_hint_text_is_not_screen_unchanged(atlas_factory, store):
    edit = idx_of("conversation_hint.xml", rid="compose_message_text")
    send = idx_of("conversation_hint.xml", rid="send_message_button_icon")
    nav = FakeNavigator(
        [resp("Conversation", actions=[ai_type(edit, "{message}"), ai_tap(send)])]
    )
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    first = run.next_step(_hint_obs("Text message"))
    assert first.type == "type_text"
    run.report(Outcome(ok=True))
    second = run.next_step(_hint_obs("ab"))
    assert second.type == "tap" and len(nav.requests) == 1
    policy = store.get_policy(GOAL, first.screen_id)
    assert policy.failure == 0


# ---- I1: scroll-until-visible for a literal (non-templated) target --------------


def test_scroll_until_visible_finds_literal_target(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    atlas = atlas_factory(nav)
    run = atlas.start_run("d", "Ouvrir Zoé", {})
    screen_id = run.next_step(obs(LIST, locale="fr-FR")).screen_id
    run.finish("aborted")
    name = Selector(
        resource_id="com.google.android.apps.messaging:id/conversation_name",
        text="Zoé",
        locale="fr-FR",
    )
    policy = store.save_policy(
        goal="Ouvrir Zoé",
        screen_id=screen_id,
        scope="goal",
        recipe=[
            RecipeStep(type="swipe", direction="up"),
            RecipeStep(type="tap", selectors=[name]),
        ],
    )
    store.confirm_policies([policy.id])
    xml = read_fixture(LIST)
    pkg = "com.google.android.apps.messaging"

    def page(a: str, b: str) -> Observation:
        dump = xml.replace('text="Paul"', f'text="{a}"').replace(
            'text="Marie"', f'text="{b}"'
        )
        return Observation(
            ui_dump=dump, package=pkg, screen_size=(1080, 2400), locale="fr-FR"
        )

    run = atlas.start_run("d", "Ouvrir Zoé", {})
    assert run.next_step(page("Paul", "Marie")).type == "swipe"
    run.report(Outcome(ok=True))
    assert run.next_step(page("Luc", "Anne")).type == "swipe"  # not the wrong row
    run.report(Outcome(ok=True))
    a = run.next_step(page("Léa", "Zoé"))
    assert a.type == "tap" and a.source == "atlas"
    assert a.target.bounds == (180, 560, 800, 620)  # Zoé's row (Marie's slot)


# ---- M3: swipes before a selector-less step are never collapsed -----------------


def test_collapse_swipes_keeps_runs_before_a_blind_step():
    from adb_atlas.engine.serve import collapse_swipes

    up = RecipeStep(type="swipe", direction="up")
    down = RecipeStep(type="swipe", direction="down")
    blind = RecipeStep(type="tap", rel_point=(0.5, 0.5))
    named = RecipeStep(type="tap", selectors=[Selector(resource_id="x")])
    assert collapse_swipes([up, up, up, blind]) == [up, up, up, blind]
    assert collapse_swipes([up, up, named]) == [up, named]  # re-served until visible
    assert collapse_swipes([up, up]) == [up]
    assert collapse_swipes([up, up, down, down, named]) == [up, up, down, named]


# ---- I4 in graph navigation: global obstacles must be proven ---------------------


def test_navigation_skips_an_unproven_obstacle_policy(store):
    from test_navigate import BACK, nav_atlas, o, register, tap_on

    ids = {"A": register(store, "A"), "C": register(store, "C", is_obstacle=True)}
    policy = store.save_policy(
        scope="global", goal=None, screen_id=ids["C"], recipe=[tap_on("C", "button2")]
    )
    store.record_transition(ids["C"], ids["A"], "g", BACK)
    atlas, _ = nav_atlas(store)
    first = atlas.navigate("d", ids["A"]).next_step(o("C"))
    assert first.type == "back"  # success 0: the obstacle recipe is not trusted
    store.confirm_policies([policy.id])
    second = atlas.navigate("d", ids["A"]).next_step(o("C"))
    assert second.type == "tap" and second.target.selector.resource_id.endswith(
        "button2"
    )
