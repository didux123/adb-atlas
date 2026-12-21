"""Task 19 B: a global obstacle recipe only ever dismisses.

Real phone: the YouTube "watch history" popup was closed by its global recipe;
the next screen still matched the popup's fingerprint (the dialog was gone), the
recipe was replayed, its selector was not found, the AI was asked to repair and
answered the goal action ("tap Search YouTube", not an obstacle). That answer
was merged into the global recipe as an extra selector, so every later goal and
navigation tapped "Search YouTube" when the popup's button was absent.
"""

from helpers import ai_tap, ai_type, idx_of, obs, obs_xml, read_fixture, resp

from adb_atlas import Outcome
from adb_atlas.ai.schema import AiAction
from adb_atlas.engine import serve
from adb_atlas.testing import FakeNavigator

POPUP = "popup_rate_app.xml"
LATER = idx_of(POPUP, rid="button2")
GOAL = "Rechercher une vidéo"

LOCALE = "fr-FR"  # a selector's literal label is checked in its own language
# the same screen once the dialog's "Plus tard" button is gone: a search button
# shows at its place. The fingerprint ignores texts: the screen still matches the
# popup, but the obstacle's selector ("Plus tard") is not found. Another button is
# selected: the local state changed, the tap did something.
GONE_XML = (
    read_fixture(POPUP)
    .replace('text="Plus tard"', 'text="Rechercher"')
    .replace(
        'text="Noter" resource-id="android:id/button1" class="android.widget.Button"'
        ' package="com.example.app" content-desc="" checkable="false" checked="false"'
        ' clickable="true" enabled="true" focusable="false" focused="false"'
        ' scrollable="false" long-clickable="false" password="false" selected="false"',
        'text="Noter" resource-id="android:id/button1" class="android.widget.Button"'
        ' package="com.example.app" content-desc="" checkable="false" checked="false"'
        ' clickable="true" enabled="true" focusable="false" focused="false"'
        ' scrollable="false" long-clickable="false" password="false" selected="true"',
    )
)
assert GONE_XML.count('selected="true"') == 1
SEARCH = LATER  # the replaced node keeps the button's element index


def popup():
    return obs(POPUP, locale=LOCALE)


def gone():
    return obs_xml(GONE_XML, locale=LOCALE)


def global_policy(store, screen_id):
    return store.get_policy("any", screen_id, scope="global")


def selector_texts(policy) -> list[list[str | None]]:
    return [[s.text for s in step.selectors] for step in policy.recipe]


def test_youtube_sequence_goal_answer_never_merged_into_global_recipe(
    atlas_factory, store
):
    """1. obstacle recipe served; 2. same fingerprint, dialog gone (selector not
    found); 3. the AI answers a goal action: never stored in the global policy."""
    nav = FakeNavigator(
        [
            resp("Invite historique", [ai_tap(LATER)], is_obstacle=True),
            # the repair consult: the AI sees the search page, answers the goal
            resp("Invite historique", [ai_tap(SEARCH)], is_obstacle=False),
        ]
    )
    run = atlas_factory(nav).start_run("d", GOAL, {})
    first = run.next_step(popup())
    assert first.type == "tap" and first.target.selector.text == "Plus tard"
    run.report(Outcome(ok=True))
    policy = global_policy(store, first.screen_id)
    assert selector_texts(policy) == [["Plus tard"]]

    a = run.next_step(gone())
    assert a.screen_id == first.screen_id  # still the popup's fingerprint
    assert nav.requests[-1].hint == "selector not found"
    assert a.type == "tap" and a.target.selector.text == "Rechercher"
    assert a.source == "ai"

    after = global_policy(store, first.screen_id)
    assert after.id == policy.id
    assert selector_texts(after) == [["Plus tard"]]  # untouched
    detail = store.screen_detail(first.screen_id)["policies"]
    assert [p["scope"] for p in detail] == ["global"]  # served only, never stored


def test_goal_answer_on_replayed_obstacle_in_a_later_run(atlas_factory, store):
    """Same sequence from a later run: the proven obstacle replays at once."""
    learn = FakeNavigator([resp("Invite", [ai_tap(LATER)], is_obstacle=True)])
    atlas = atlas_factory(learn)
    r1 = atlas.start_run("d", "Autre but", {})
    sid = r1.next_step(popup()).screen_id
    r1.report(Outcome(ok=True))
    r1.finish("aborted")
    store.confirm_policies([global_policy(store, sid).id])

    nav = FakeNavigator([resp("Invite", [ai_tap(SEARCH)])])
    r2 = atlas_factory(nav).start_run("d", GOAL, {})
    a = r2.next_step(gone())
    assert a.screen_id == sid and a.target.selector.text == "Rechercher"
    assert selector_texts(global_policy(store, sid)) == [["Plus tard"]]

    # a third run on the popup: the obstacle recipe still only dismisses
    r3 = atlas_factory(FakeNavigator([])).start_run("d", "Encore", {})
    replay = r3.next_step(popup())
    assert replay.source == "atlas" and replay.target.selector.text == "Plus tard"


def test_obstacle_answer_with_type_text_is_downgraded_to_goal_scope(
    atlas_factory, store
):
    title = idx_of(POPUP, text="Aimez-vous l'application ?")
    nav = FakeNavigator(
        [
            resp(
                "Invite",
                [ai_type(title, "{query}"), ai_tap(LATER)],
                is_obstacle=True,
            )
        ]
    )
    run = atlas_factory(nav).start_run("d", "Chercher {query}", {"query": "chat"})
    a = run.next_step(popup())
    assert a.type == "type_text"
    detail = store.screen_detail(a.screen_id)
    assert [p["scope"] for p in detail["policies"]] == ["goal"]
    assert detail["is_obstacle"] is True  # the screen keeps what the AI said
    call = store.ai_calls(run.id)[-1]
    assert call["outcome"] == "ok" and "obstacle" in (call["error"] or "")


def test_obstacle_answer_with_more_than_two_steps_is_downgraded(atlas_factory, store):
    back = AiAction(type="back")
    nav = FakeNavigator([resp("Invite", [back, back, back], is_obstacle=True)])
    run = atlas_factory(nav).start_run("d", GOAL, {})
    a = run.next_step(popup())
    detail = store.screen_detail(a.screen_id)["policies"]
    assert [p["scope"] for p in detail] == ["goal"]


def test_dismissal_answer_stays_global(atlas_factory, store):
    nav = FakeNavigator(
        [resp("Invite", [AiAction(type="wait"), ai_tap(LATER)], is_obstacle=True)]
    )
    run = atlas_factory(nav).start_run("d", GOAL, {})
    a = run.next_step(popup())
    detail = store.screen_detail(a.screen_id)["policies"]
    assert [p["scope"] for p in detail] == ["global"]
    assert store.ai_calls(run.id)[-1]["error"] is None


def test_dismissal_only_rule():
    from adb_atlas.recipe import RecipeStep

    def steps(*types):
        return [RecipeStep(type=t) for t in types]

    assert serve.dismissal_only(steps("tap"))
    assert serve.dismissal_only(steps("long_press", "back"))
    assert serve.dismissal_only(steps("wait", "tap"))
    assert not serve.dismissal_only([])
    assert not serve.dismissal_only(steps("tap", "tap", "tap"))
    for bad in ("type_text", "push_file", "need_variable", "launch_app", "swipe"):
        assert not serve.dismissal_only(steps(bad)), bad


def test_stored_global_recipe_with_type_text_is_never_replayed(atlas_factory, store):
    from adb_atlas.recipe import RecipeStep

    learn = FakeNavigator([resp("Invite", [ai_tap(LATER)], is_obstacle=True)])
    atlas = atlas_factory(learn)
    r1 = atlas.start_run("d", "Autre", {})
    sid = r1.next_step(popup()).screen_id
    r1.finish("aborted")
    bad = store.save_policy(
        goal=None,
        screen_id=sid,
        scope="global",
        recipe=[RecipeStep(type="type_text", rel_point=(0.5, 0.5), text_template="x")],
    )
    store.confirm_policies([bad.id])
    nav = FakeNavigator([resp("Invite", [ai_tap(LATER)], is_obstacle=True)])
    a = atlas_factory(nav).start_run("d", GOAL, {}).next_step(popup())
    assert a.source == "ai" and a.type == "tap" and len(nav.requests) == 1


def test_prompt_says_obstacle_actions_only_dismiss():
    from adb_atlas.ai.prompt import system_prompt

    text = system_prompt()
    assert "only dismiss" in text and "at most 2" in text
    assert "no longer shown" in text


# ---- follow-up: global repair serve-once, no global on goal screens -------------


def test_repair_of_global_recipe_never_stores_even_an_obstacle_answer(
    atlas_factory, store
):
    """The YouTube sequence, the repair answer claiming an obstacle: a tap on
    "Rechercher" is a valid dismissal shape, still never stored."""
    nav = FakeNavigator(
        [
            resp("Invite historique", [ai_tap(LATER)], is_obstacle=True),
            resp("Invite historique", [ai_tap(SEARCH)], is_obstacle=True),
        ]
    )
    run = atlas_factory(nav).start_run("d", GOAL, {})
    first = run.next_step(popup())
    run.report(Outcome(ok=True))
    policy = global_policy(store, first.screen_id)
    a = run.next_step(gone())
    assert nav.requests[-1].hint == "selector not found"
    assert a.type == "tap" and a.target.selector.text == "Rechercher"
    after = global_policy(store, first.screen_id)
    assert after.id == policy.id and selector_texts(after) == [["Plus tard"]]
    detail = store.screen_detail(first.screen_id)["policies"]
    assert [(p["scope"], p["active"]) for p in detail] == [("global", True)]


def test_obstacle_answer_with_goal_reached_is_goal_scope(atlas_factory, store):
    nav = FakeNavigator(
        [resp("Invite", [ai_tap(LATER)], is_obstacle=True, goal_reached=True)]
    )
    run = atlas_factory(nav).start_run("d", GOAL, {})
    a = run.next_step(popup())
    detail = store.screen_detail(a.screen_id)["policies"]
    assert [p["scope"] for p in detail] == ["goal"]
    assert store.ai_calls(run.id)[-1]["error"]


def test_known_non_obstacle_screen_never_gets_a_global_policy(atlas_factory, store):
    """A confirmation dialog first learned as a goal screen, later called an
    obstacle by the AI: still goal scope."""
    nav = FakeNavigator(
        [
            resp("Confirmer", [ai_tap(LATER)]),
            resp("Confirmer", [ai_tap(LATER)], is_obstacle=True),
        ]
    )
    atlas = atlas_factory(nav)
    r1 = atlas.start_run("d", "But A", {})
    sid = r1.next_step(popup()).screen_id
    r1.finish("aborted")
    r2 = atlas.start_run("d", "But B", {})
    assert r2.next_step(popup()).source == "ai"
    assert store.get_screen(sid).is_obstacle is False
    detail = store.screen_detail(sid)["policies"]
    assert {p["scope"] for p in detail} == {"goal"}
    assert global_policy(store, sid) is None


def test_known_obstacle_screen_still_gets_its_global_policy(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Invite", [ai_tap(LATER)], is_obstacle=True),
            resp("Invite", [ai_tap(LATER)], is_obstacle=True),
        ]
    )
    atlas = atlas_factory(nav)
    r1 = atlas.start_run("d", "A", {})
    sid = r1.next_step(popup()).screen_id
    r1.finish("failed")  # unproven: the next run asks again
    r2 = atlas.start_run("d", "B", {})
    assert r2.next_step(popup()).source == "ai" and len(nav.requests) == 2
    assert global_policy(store, sid) is not None


def test_prompt_says_confirmation_dialogs_are_never_obstacles():
    from adb_atlas.ai.prompt import system_prompt

    text = system_prompt()
    assert (
        "a dialog that confirms or completes an action (send, delete, pay, buy, "
        "confirm, publish) is never an obstacle" in " ".join(text.lower().split())
    )
