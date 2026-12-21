"""Instance-specific screens declared by the AI (task 15): a screen specific to a
variable instance (a conversation with {contact}, a profile of {profile}) is
replayed only when that instance is shown; otherwise the AI is asked."""

from helpers import ai_tap, ai_type, idx_of, obs, obs_xml, read_fixture, resp

from adb_atlas import Outcome, Secret
from adb_atlas.ai.schema import AiAction
from adb_atlas.testing import FakeNavigator

GOAL = "Envoyer {message} à {contact}"
EMPTY = "conversation_empty.xml"
FILLED = "conversation_filled.xml"
LIST = "messages_list_3.xml"
EDIT = idx_of(EMPTY, rid="compose_message_text")
SEND = idx_of(EMPTY, rid="send_message_button_icon")
LATER = idx_of("popup_rate_app.xml", rid="button2")
HINT = "this screen is specific to {contact}: the shown instance does not match"
BACK = AiAction(type="back")


def conv(name: str, title: str):
    """Conversation observation whose header shows `title` instead of Paul."""
    return obs_xml(read_fixture(name).replace('text="Paul"', f'text="{title}"'))


def conversation(**kw):
    return resp(
        "Conversation",
        actions=[ai_type(EDIT, "{message}"), ai_tap(SEND)],
        screen_instance=["{contact}"],
        **kw,
    )


def policies(store, screen_id):
    return store.screen_detail(screen_id)["policies"]


def learn(atlas, contact="0600000000", title="06 00 00 00 00"):
    """Learn type + send on a conversation; aborted = confirmed (replayable)."""
    run = atlas.start_run("d", GOAL, {"contact": contact, "message": "ab"})
    typed = run.next_step(conv(EMPTY, title))
    assert typed.type == "type_text" and typed.source == "ai"
    run.report(Outcome(ok=True))
    assert run.next_step(conv(FILLED, title)).type == "tap"
    run.report(Outcome(ok=True))
    run.finish("aborted")
    return typed.screen_id


def served(store, run):
    return [(s["action"]["type"], s["source"]) for s in store.run_steps(run.id)]


# ---- storage ------------------------------------------------------------------


def test_policy_stores_instance_templates(atlas_factory, store):
    screen = learn(atlas_factory(FakeNavigator([conversation()])))
    (p,) = policies(store, screen)
    assert p["instance_templates"] == ["{contact}"]


def test_global_obstacle_never_gets_instance_templates(atlas_factory, store):
    popup = resp(
        "Popup",
        actions=[ai_tap(LATER)],
        is_obstacle=True,
        screen_instance=["{contact}"],
    )
    run = atlas_factory(FakeNavigator([popup])).start_run(
        "d", GOAL, {"contact": "Paul", "message": "ab"}
    )
    a = run.next_step(obs("popup_rate_app.xml"))
    (p,) = policies(store, a.screen_id)
    assert p["scope"] == "global" and p["instance_templates"] == []


def test_unknown_instance_variable_is_an_invalid_answer(atlas_factory, store):
    bad = resp(
        "Conversation",
        actions=[ai_type(EDIT, "{message}")],
        screen_instance=["{nope}"],
    )
    nav = FakeNavigator([bad, conversation()])
    run = atlas_factory(nav).start_run("d", GOAL, {"contact": "Paul", "message": "a"})
    a = run.next_step(conv(EMPTY, "Paul"))
    assert a.type == "type_text" and len(nav.requests) == 2
    assert (
        "screen_instance" in nav.requests[1].hint and "{nope}" in nav.requests[1].hint
    )
    outcomes = [c["outcome"] for c in store.ai_calls(run.id)]
    assert outcomes == ["invalid", "ok"]


# ---- replay check -------------------------------------------------------------


def test_replay_blocked_when_another_contact_is_shown(atlas_factory, store):
    """The real-phone bug: Messages reopened the PREVIOUS conversation."""
    screen = learn(atlas_factory(FakeNavigator([conversation()])))
    (before,) = policies(store, screen)
    nav = FakeNavigator(
        [resp("Conversation", actions=[BACK], screen_instance=["{contact}"])]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "cd"}
    )
    a = run.next_step(conv(EMPTY, "06 00 00 00 00"))
    assert (a.type, a.source) == ("back", "ai")
    assert len(nav.requests) == 1 and HINT in nav.requests[0].hint
    run.report(Outcome(ok=True))
    # serve-only: the corrective answer did not replace the conversation policy
    (after,) = policies(store, screen)
    assert after["id"] == before["id"] and after["recipe"] == before["recipe"]
    assert after["active"] is True and after["instance_templates"] == ["{contact}"]
    run.finish("aborted")
    assert served(store, run) == [("back", "ai")]  # never typed, never sent
    (after,) = policies(store, screen)
    assert after["success"] == before["success"]  # nothing confirmed for it


def test_replay_allowed_when_contact_matches_despite_formatting(atlas_factory, store):
    learn(atlas_factory(FakeNavigator([conversation()])))
    nav = FakeNavigator([])
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "+33 6 12 34 56 78", "message": "cd"}
    )
    a = run.next_step(conv(EMPTY, "06 12 34 56 78"))
    assert (a.type, a.source) == ("type_text", "atlas")
    run.report(Outcome(ok=True))
    b = run.next_step(conv(FILLED, "06 12 34 56 78"))
    assert (b.type, b.source) == ("tap", "atlas")
    assert nav.requests == []


def test_instance_changing_mid_recipe_stops_the_replay(atlas_factory, store):
    learn(atlas_factory(FakeNavigator([conversation()])))
    nav = FakeNavigator(
        [resp("Conversation", actions=[BACK], screen_instance=["{contact}"])]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "cd"}
    )
    assert run.next_step(conv(EMPTY, "06 12 34 56 78")).source == "atlas"
    run.report(Outcome(ok=True))
    a = run.next_step(conv(FILLED, "06 00 00 00 00"))  # another conversation now
    assert (a.type, a.source) == ("back", "ai") and HINT in nav.requests[0].hint
    assert [t for t, _ in served(store, run)] == ["type_text", "back"]


def test_secret_instance_is_never_replayed_blindly(atlas_factory, store):
    """A Secret can never be checked on screen: treated as not shown."""
    variables = {"contact": Secret("0600000000"), "message": "ab"}
    for _ in range(2):  # every run asks the AI: nothing replayable is stored
        nav = FakeNavigator([conversation()])
        run = atlas_factory(nav).start_run("d", GOAL, variables)
        a = run.next_step(conv(EMPTY, "06 00 00 00 00"))
        assert (a.type, a.source) == ("type_text", "ai") and len(nav.requests) == 1
        run.report(Outcome(ok=True))
        assert run.next_step(conv(FILLED, "06 00 00 00 00")).source == "ai"
        run.report(Outcome(ok=True))
        run.finish("aborted")
        assert policies(store, a.screen_id) == []  # served only, never stored
    # a stored policy whose template names a Secret (e.g. learned before the
    # variable became secret) is not replayed blindly either
    from adb_atlas.recipe import RecipeStep

    store.save_policy(
        goal=GOAL,
        screen_id=a.screen_id,
        recipe=[RecipeStep(type="back")],
        scope="goal",
        instance_templates=["{contact}"],
        source="ai",
    )
    store.confirm_policies([policies(store, a.screen_id)[0]["id"]])
    nav = FakeNavigator([resp("Conversation", actions=[BACK])])
    run = atlas_factory(nav).start_run("d", GOAL, variables)
    a = run.next_step(conv(EMPTY, "06 00 00 00 00"))
    assert a.source == "ai" and HINT in nav.requests[0].hint


def test_unproven_policy_relearned_only_when_instance_matches(atlas_factory, store):
    """Persist rule: an AI answer replaces an instance policy only when its
    instance is shown; a mismatch consult is served for this visit only."""
    atlas = atlas_factory(FakeNavigator([conversation()]))
    run = atlas.start_run("d", GOAL, {"contact": "0600000000", "message": "ab"})
    screen = run.next_step(conv(EMPTY, "06 00 00 00 00")).screen_id
    run.finish("failed")  # unproven: never replayed, the AI is asked again
    (old,) = policies(store, screen)
    variables = {"contact": "0612345678", "message": "cd"}
    nav = FakeNavigator([conversation()])
    run = atlas_factory(nav).start_run("d", GOAL, variables)
    assert run.next_step(conv(EMPTY, "06 00 00 00 00")).source == "ai"
    assert HINT in nav.requests[0].hint
    run.finish("aborted")
    assert [p["id"] for p in policies(store, screen)] == [old["id"]]  # serve-only
    nav = FakeNavigator([conversation()])
    run = atlas_factory(nav).start_run("d", GOAL, variables)
    assert run.next_step(conv(EMPTY, "06 12 34 56 78")).source == "ai"
    assert nav.requests[0].hint is None
    new = policies(store, screen)[-1]
    assert new["id"] != old["id"] and new["active"] is True
    assert new["instance_templates"] == ["{contact}"]


# ---- terminal fast path ---------------------------------------------------------


def _learn_terminal(atlas):
    run = atlas.start_run("d", GOAL, {"contact": "Paul", "message": "ab"})
    run.next_step(conv(EMPTY, "Paul"))
    run.report(Outcome(ok=True))
    run.next_step(conv(FILLED, "Paul"))
    run.report(Outcome(ok=True))
    done = run.next_step(obs(LIST))
    assert done.type == "done" and done.source == "ai"


def _replay_to_list(atlas, contact):
    run = atlas.start_run("d", GOAL, {"contact": contact, "message": "cd"})
    assert run.next_step(conv(EMPTY, contact)).source == "atlas"
    run.report(Outcome(ok=True))
    assert run.next_step(conv(FILLED, contact)).source == "atlas"
    run.report(Outcome(ok=True))
    return run, run.next_step(obs(LIST))


def test_terminal_fast_path_after_a_checked_replay(atlas_factory):
    """A replayed instance recipe checked its instance before each step (header
    shows the contact): its terminal screen proves the goal without AI, even
    when the contact is not visible there (task 16)."""
    nav = FakeNavigator(
        [conversation(goal_reached=True), resp("Liste", goal_reached=True)]
    )
    atlas = atlas_factory(nav)
    _learn_terminal(atlas)
    for contact in ("Julien", "Sophie"):  # on the list or not
        _, done = _replay_to_list(atlas, contact)
        assert (done.type, done.source) == ("done", "atlas") and len(nav.requests) == 2


def test_expected_instance_on_the_terminal_screen():
    from adb_atlas.contract import Selector
    from adb_atlas.engine.run import expected_instance
    from adb_atlas.engine.state import Recipe
    from adb_atlas.instance import InstanceNode

    node = InstanceNode(template="{contact}", selector=Selector(resource_id="t"))

    def recipe(terminal, checked):
        return Recipe(
            1,
            5,
            [],
            True,
            "atlas",
            "goal",
            terminal=terminal,
            instance=(node,),
            check_instance=checked,
        )

    assert expected_instance(recipe(9, True)) == ()  # checked before each step
    assert expected_instance(recipe(5, False)) == (node,)  # same screen: the node
    # another screen: the node designates nothing there, the template stays
    assert expected_instance(recipe(9, False)) == (InstanceNode(template="{contact}"),)


# ---- app-agnostic: a profile page of a non-messaging app ----------------------

PROFILE = "profile_page.xml"
FOLLOW = idx_of(PROFILE, rid="follow_button")


def profile(name: str):
    return obs_xml(read_fixture(PROFILE).replace("Alice Martin", name))


def test_profile_page_instance_is_app_agnostic(atlas_factory, store):
    page = resp("Profil", actions=[ai_tap(FOLLOW)], screen_instance=["{profile}"])
    atlas = atlas_factory(FakeNavigator([page]))
    run = atlas.start_run("d", "Suivre {profile}", {"profile": "Alice Martin"})
    assert run.next_step(profile("Alice Martin")).type == "tap"
    run.report(Outcome(ok=True))
    run.finish("aborted")
    # another profile shown: never tap Follow blindly
    nav = FakeNavigator([resp("Profil", actions=[BACK])])
    run = atlas_factory(nav).start_run("d", "Suivre {profile}", {"profile": "Bob D."})
    a = run.next_step(profile("Alice Martin"))
    assert (a.type, a.source) == ("back", "ai")
    assert "specific to {profile}" in nav.requests[0].hint
    run.finish("aborted")
    # the right profile shown (other case/punctuation): replayed without AI
    nav = FakeNavigator([])
    run = atlas_factory(nav).start_run("d", "Suivre {profile}", {"profile": "bob d"})
    a = run.next_step(profile("Bob D."))
    assert (a.type, a.source) == ("tap", "atlas") and nav.requests == []


def test_served_only_goal_steps_credit_no_stored_policy(atlas_factory, store):
    """The goal reached after a serve-only recipe is not credited to the list."""
    fab = idx_of(LIST, rid="start_chat_fab")
    atlas = atlas_factory(
        FakeNavigator([resp("Liste", actions=[ai_tap(fab)]), conversation()])
    )
    run = atlas.start_run("d", GOAL, {"contact": "0600000000", "message": "ab"})
    list_id = run.next_step(obs(LIST)).screen_id
    run.report(Outcome(ok=True))
    learn_steps = [conv(EMPTY, "06 00 00 00 00"), conv(FILLED, "06 00 00 00 00")]
    for o in learn_steps:
        run.next_step(o)
        run.report(Outcome(ok=True))
    run.finish("aborted")
    nav = FakeNavigator(
        [conversation(goal_reached=True), resp("Liste", goal_reached=True)]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "cd"}
    )
    assert run.next_step(obs(LIST)).source == "atlas"
    run.report(Outcome(ok=True))
    for o in learn_steps:  # the wrong conversation: the AI's answer, served only
        assert run.next_step(o).source == "ai"
        run.report(Outcome(ok=True))
    done = run.next_step(obs(LIST))
    assert done.type == "done" and done.source == "ai"
    (liste,) = policies(store, list_id)
    assert liste["completes_goal"] is False and liste["terminal_screen_id"] is None
