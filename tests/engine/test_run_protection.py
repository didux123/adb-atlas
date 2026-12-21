"""Task 16: reliable instance protection (instance node, union of templates,
automatic detection, caller entity hint) and the final-review residuals R1/R2."""

import pytest
from helpers import ai_tap, ai_type, idx_of, obs, obs_xml, read_fixture, resp

from adb_atlas import Outcome
from adb_atlas.ai.schema import AiAction, InstanceRef
from adb_atlas.engine.discover import ALREADY_SERVED_HINT
from adb_atlas.recipe import RecipeStep
from adb_atlas.testing import FakeNavigator

GOAL = "Envoyer {message} à {contact}"
EMPTY = "conversation_empty.xml"
FILLED = "conversation_filled.xml"
LIST = "messages_list_3.xml"
POP = "popup_rate_app.xml"
EDIT = idx_of(EMPTY, rid="compose_message_text")
SEND = idx_of(EMPTY, rid="send_message_button_icon")
TITLE = idx_of(EMPTY, rid="conversation_title")
UP = idx_of(EMPTY, rid="id/up")
FAB = idx_of(LIST, rid="start_chat_fab")
LATER = idx_of(POP, rid="button2")
BACK = AiAction(type="back")
HINT = "this screen is specific to {contact}: the shown instance does not match"
BUBBLE = 'text="On se voit demain ?"'


def conv(name: str, title: str, *, up: str | None = None, bubble: str | None = None):
    """Conversation whose header shows `title`; optionally the back button's
    description (`up`, a non-editable node outside the list) or the history
    bubble (inside the scrollable message list) show other texts."""
    xml = read_fixture(name).replace('text="Paul"', f'text="{title}"', 1)
    if up is not None:
        xml = xml.replace('content-desc="Retour"', f'content-desc="{up}"')
    if bubble is not None:
        xml = xml.replace(BUBBLE, f'text="{bubble}"')
    return obs_xml(xml)


def ref(template="{contact}", idx: int | None = TITLE) -> InstanceRef:
    return InstanceRef(template=template, element_index=idx)


def conversation(instance=None, **kw):
    return resp(
        "Conversation",
        actions=[ai_type(EDIT, "{message}"), ai_tap(SEND)],
        screen_instance=instance if instance is not None else [ref()],
        **kw,
    )


def policies(store, screen_id):
    return store.screen_detail(screen_id)["policies"]


def active(store, screen_id):
    (p,) = [p for p in policies(store, screen_id) if p["active"]]
    return p


def learn(atlas, contact="0600000000", title="06 00 00 00 00", **conv_kw):
    run = atlas.start_run("d", GOAL, {"contact": contact, "message": "ab"})
    typed = run.next_step(conv(EMPTY, title, **conv_kw))
    assert typed.type == "type_text"
    run.report(Outcome(ok=True))
    assert run.next_step(conv(FILLED, title, **conv_kw)).type == "tap"
    run.report(Outcome(ok=True))
    run.finish("aborted")
    return typed.screen_id


def sends(store, run):
    return [
        s
        for s in store.run_steps(run.id)
        if s["action"]["type"] == "tap"
        and "send" in (s["action"]["target"]["selector"] or {}).get("resource_id", "")
    ]


# ---- A2: instance node ------------------------------------------------------------


def test_instance_node_stored_from_ai_element_without_the_value(atlas_factory, store):
    screen = learn(atlas_factory(FakeNavigator([conversation()])))
    p = active(store, screen)
    assert p["instance_templates"] == ["{contact}"]
    (node,) = p["instance_nodes"]
    assert node["template"] == "{contact}"
    assert node["selector"]["resource_id"].endswith("conversation_title")
    assert node["selector"]["text"] is None and node["selector"]["content_desc"] is None


def test_editable_instance_element_is_dropped_template_kept(atlas_factory, store):
    # the number shows twice outside lists: no automatic detection either
    nav = FakeNavigator([conversation([ref(idx=EDIT)])])
    screen = learn(atlas_factory(nav), up="06 00 00 00 00")
    (node,) = active(store, screen)["instance_nodes"]
    assert node == {"template": "{contact}", "selector": None}


def test_replay_compares_only_the_instance_node(atlas_factory, store):
    """The target's number elsewhere on screen does not prove the conversation."""
    learn(atlas_factory(FakeNavigator([conversation()])))
    nav = FakeNavigator([resp("Conversation", actions=[BACK])])
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "cd"}
    )
    a = run.next_step(conv(EMPTY, "06 00 00 00 00", up="06 12 34 56 78"))
    assert (a.type, a.source) == ("back", "ai") and HINT in nav.requests[0].hint
    # the right header: replayed without AI
    nav = FakeNavigator([])
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "cd"}
    )
    a = run.next_step(conv(EMPTY, "+33 6 12 34 56 78"))
    assert (a.type, a.source) == ("type_text", "atlas") and nav.requests == []


def test_history_bubble_with_the_target_does_not_prove_the_conversation(
    atlas_factory, store
):
    """No node known: whole-screen token rule, message history excluded."""
    first = atlas_factory(FakeNavigator([resp("Conversation", actions=[BACK])]))
    run = first.start_run("d", GOAL, {"contact": "Zorglub", "message": "ab"})
    screen = run.next_step(conv(EMPTY, "Marie")).screen_id
    run.finish("aborted")
    store.save_policy(
        goal=GOAL,
        screen_id=screen,
        recipe=[RecipeStep(type="back")],
        scope="goal",
        instance_templates=["{contact}"],
    )
    store.confirm_policies([active(store, screen)["id"]])
    for contact, bubble in (
        ("0612345678", "Appelle le 06 12 34 56 78"),
        ("Julien", "Tu as vu Julien ?"),
    ):
        nav = FakeNavigator([resp("Conversation", actions=[BACK])])
        run = atlas_factory(nav).start_run(
            "d", GOAL, {"contact": contact, "message": "cd"}
        )
        a = run.next_step(conv(EMPTY, "Marie", bubble=bubble))
        assert a.source == "ai" and HINT in nav.requests[0].hint


def test_short_value_is_never_verified(atlas_factory, store):
    """'Al' is never found in 'Salut Al…': cannot be verified, the AI decides."""
    learn(atlas_factory(FakeNavigator([conversation()])))
    nav = FakeNavigator([resp("Conversation", actions=[BACK])])
    run = atlas_factory(nav).start_run("d", GOAL, {"contact": "Al", "message": "cd"})
    assert run.next_step(conv(EMPTY, "Al")).source == "ai"


# ---- A1: never lose templates -----------------------------------------------------


def test_relearn_without_screen_instance_keeps_the_protection(atlas_factory, store):
    """Review probe: the AI forgets screen_instance on a relearn."""
    screen = learn(atlas_factory(FakeNavigator([conversation()])))
    old = active(store, screen)
    for _ in range(3):  # no longer proven: the AI is asked again
        store.record_policy_failure(old["id"], 99)
    forgetful = conversation([])
    # the number shows twice outside lists: the automatic detection stays out
    learn(atlas_factory(FakeNavigator([forgetful])), up="06 00 00 00 00")
    new = active(store, screen)
    assert new["id"] != old["id"]
    assert new["instance_templates"] == ["{contact}"]
    assert new["instance_nodes"] == old["instance_nodes"]  # the header kept
    nav = FakeNavigator([resp("Conversation", actions=[BACK])])
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "cd"}
    )
    a = run.next_step(conv(EMPTY, "06 00 00 00 00"))
    assert (a.type, a.source) == ("back", "ai")  # never type + send blindly


def test_extend_without_screen_instance_keeps_the_nodes(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp(
                "Conversation",
                actions=[ai_type(EDIT, "{message}")],
                screen_instance=[ref()],
            ),
            resp("Conversation", actions=[ai_tap(SEND)]),  # extend, no instance
        ]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0600000000", "message": "ab"}
    )
    screen = run.next_step(conv(EMPTY, "06 00 00 00 00", up="06 00 00 00 00")).screen_id
    run.report(Outcome(ok=True))
    tap = run.next_step(conv(FILLED, "06 00 00 00 00", up="06 00 00 00 00"))
    assert tap.type == "tap" and "recipe finished" in nav.requests[-1].hint
    p = active(store, screen)
    assert len(p["recipe"]) == 2
    assert p["instance_nodes"][0]["selector"]["resource_id"].endswith(
        "conversation_title"
    )


# ---- A3: automatic detection --------------------------------------------------------


def test_auto_detection_marks_a_unique_node(atlas_factory, store):
    screen = learn(
        atlas_factory(FakeNavigator([conversation([])])),
        contact="Julien",
        title="Julien",
    )
    (node,) = active(store, screen)["instance_nodes"]
    assert node["template"] == "{contact}"
    assert node["selector"]["resource_id"].endswith("conversation_title")


def test_auto_detection_ambiguous_marks_nothing(atlas_factory, store):
    screen = learn(
        atlas_factory(FakeNavigator([conversation([])])),
        contact="Julien",
        title="Julien",
        up="Julien",
    )
    assert active(store, screen)["instance_templates"] == []


def test_auto_detection_ignores_lists(atlas_factory, store):
    """Julien is a row of the (scrollable) conversations list: generic screen."""
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "Julien", "message": "ab"}
    )
    screen = run.next_step(obs(LIST)).screen_id
    assert active(store, screen)["instance_templates"] == []


# ---- A4: caller hint ----------------------------------------------------------------


def test_entity_vars_validated_and_passed_to_the_ai(atlas_factory, store):
    atlas = atlas_factory(FakeNavigator([conversation()]))
    variables = {"contact": "0600000000", "message": "ab"}
    with pytest.raises(ValueError, match="nope"):
        atlas.start_run("d", GOAL, variables, entity_vars=["nope"])
    assert store.recent_runs() == []  # no run row created
    nav = FakeNavigator([conversation()])
    run = atlas_factory(nav).start_run("d", GOAL, variables, entity_vars=["contact"])
    run.next_step(conv(EMPTY, "06 00 00 00 00"))
    assert nav.requests[0].entity_vars == ["contact"]
    assert store.ai_calls(run.id)[0]["request"]["entity_vars"] == ["contact"]


def test_entity_var_outside_the_goal_is_auto_detected(atlas_factory, store):
    """Goal text without {contact}: the caller's entity hint enables detection."""
    nav = FakeNavigator([conversation([])])
    run = atlas_factory(nav).start_run(
        "d",
        "Envoyer {message}",
        {"contact": "Julien", "message": "ab"},
        entity_vars=["contact"],
    )
    screen = run.next_step(conv(EMPTY, "Julien")).screen_id
    assert active(store, screen)["instance_templates"] == ["{contact}"]


# ---- A6: serve-only completion marks the stored policy served ---------------------


def test_serve_only_completion_marks_the_existing_policy_served(atlas_factory, store):
    screen = learn(atlas_factory(FakeNavigator([conversation()])))
    nav = FakeNavigator(
        [
            conversation(),
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[BACK]),
        ]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "cd"}
    )
    # wrong conversation: the AI's answer is served only
    assert run.next_step(conv(EMPTY, "06 00 00 00 00")).source == "ai"
    run.report(Outcome(ok=True))
    assert run.next_step(conv(FILLED, "06 00 00 00 00")).source == "ai"
    run.report(Outcome(ok=True))
    assert run.next_step(obs(LIST)).source == "ai"
    run.report(Outcome(ok=True))
    # a cycle back to the right conversation: the stored policy is never
    # replayed blindly (no double send)
    a = run.next_step(conv(EMPTY, "06 12 34 56 78"))
    assert (a.type, a.source) == ("back", "ai")
    assert ALREADY_SERVED_HINT in nav.requests[-1].hint
    assert len(policies(store, screen)) == 1  # nothing stored over it


def test_back_from_the_wrong_conversation_then_replay_on_the_right_one(
    atlas_factory, store
):
    """The real-phone flow: Messages reopens the previous conversation, the AI
    goes back (served only, pure navigation), then the right conversation shows:
    the stored recipe replays (a 'back' never counts as executing the recipe)."""
    learn(atlas_factory(FakeNavigator([conversation()])))
    nav = FakeNavigator(
        [resp("Conversation", actions=[BACK]), resp("Liste", actions=[ai_tap(FAB)])]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "cd"}
    )
    assert run.next_step(conv(EMPTY, "06 00 00 00 00")).type == "back"
    run.report(Outcome(ok=True))
    assert run.next_step(obs(LIST)).type == "tap"
    run.report(Outcome(ok=True))
    a = run.next_step(conv(EMPTY, "06 12 34 56 78"))
    assert (a.type, a.source) == ("type_text", "atlas") and len(nav.requests) == 2


# ---- A5: navigation -----------------------------------------------------------------


def test_navigate_home_after_a_messaging_goal(atlas_factory, store):
    """The list (terminal of the conversation policy) stays reachable."""
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(FAB)]),
            conversation(),
            resp("Liste", goal_reached=True),
        ]
    )
    atlas = atlas_factory(nav)
    run = atlas.start_run("d", GOAL, {"contact": "0600000000", "message": "ab"})
    home = run.next_step(obs(LIST)).screen_id
    run.report(Outcome(ok=True))
    conv_screen = run.next_step(conv(EMPTY, "06 00 00 00 00")).screen_id
    run.report(Outcome(ok=True))
    run.next_step(conv(FILLED, "06 00 00 00 00"))
    run.report(Outcome(ok=True))
    assert run.next_step(obs(LIST)).type == "done"
    assert active(store, conv_screen)["terminal_screen_id"] == home
    # the conversation's back arrow leads to the list
    store.record_transition(conv_screen, home, "", RecipeStep(type="back"))
    a = atlas.navigate("d", home).next_step(conv(EMPTY, "06 00 00 00 00"))
    assert a.type == "back", a.reason


# ---- R1: a cycle consult never overwrites the first-visit recipe ------------------


def test_revisit_answer_never_overwrites_the_first_visit_recipe(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[ai_type(EDIT, "{message}"), ai_tap(SEND)]),
            resp("Liste", actions=[ai_tap(FAB)]),  # revisit: already executed
            resp("Conversation", actions=[BACK]),  # revisit: already executed
            resp("Liste", goal_reached=True),
        ]
    )
    goal = "G {message}"
    run = atlas_factory(nav).start_run("d", goal, {"message": "ab"})
    for o in (LIST, EMPTY, FILLED, LIST, EMPTY):
        a = run.next_step(obs(o))
        run.report(Outcome(ok=True))
    assert a.type == "back"
    assert ALREADY_SERVED_HINT in nav.requests[3].hint
    assert run.next_step(obs(LIST)).type == "done"
    conv_screen = a.screen_id
    recipe = [s["type"] for s in active(store, conv_screen)["recipe"]]
    assert recipe == ["type_text", "tap"]  # the first-visit recipe, kept
    # next run: the stored recipes replay
    nav = FakeNavigator([])
    run = atlas_factory(nav).start_run("d", goal, {"message": "ab"})
    assert run.next_step(obs(LIST)).source == "atlas"
    run.report(Outcome(ok=True))
    b = run.next_step(obs(EMPTY))
    assert (b.type, b.source) == ("type_text", "atlas")


# ---- R2: a recipe interrupted by an obstacle resumes, never restarts -------------

THREE = [ai_type(EDIT, "{message}"), ai_tap(SEND), ai_tap(UP)]


def test_obstacle_after_send_resumes_the_stored_recipe(atlas_factory, store):
    learn_nav = FakeNavigator(
        [resp("Conversation", actions=THREE), resp("Liste", goal_reached=True)]
    )
    run = atlas_factory(learn_nav).start_run("d", "G {message}", {"message": "ab"})
    for o in (EMPTY, FILLED, EMPTY):
        run.next_step(obs(o))
        run.report(Outcome(ok=True))
    assert run.next_step(obs(LIST)).type == "done"
    nav = FakeNavigator(
        [
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
        ]
    )
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    seen = []
    for o in (EMPTY, FILLED, POP, EMPTY, LIST):
        a = run.next_step(obs(o))
        seen.append((a.type, a.source))
        if a.type != "done":
            run.report(Outcome(ok=True))
    assert seen == [
        ("type_text", "atlas"),
        ("tap", "atlas"),  # send
        ("tap", "ai"),  # popup: later
        ("tap", "atlas"),  # resumed at step 3 (up), never type + send again
        ("done", "atlas"),  # the learned terminal screen
    ]
    assert len(sends(store, run)) == 1 and len(nav.requests) == 1


def test_obstacle_mid_recipe_resumes_in_the_same_run(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Conversation", actions=THREE),
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
        ]
    )
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    seen = []
    for o in (EMPTY, FILLED, POP, EMPTY):
        a = run.next_step(obs(o))
        seen.append((a.type, a.source))
        run.report(Outcome(ok=True))
    assert seen[3] == ("tap", "ai") and len(nav.requests) == 2
    assert len(sends(store, run)) == 1


def test_interrupted_recipe_is_served_once_another_goal_screen_ran(
    atlas_factory, store
):
    """Left for a non-obstacle screen: never resumed, never restarted."""
    nav = FakeNavigator(
        [
            resp("Conversation", actions=THREE),
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[BACK]),
        ]
    )
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    for o in (EMPTY, FILLED, LIST, EMPTY):
        a = run.next_step(obs(o))
        run.report(Outcome(ok=True))
    assert a.type == "back" and ALREADY_SERVED_HINT in nav.requests[-1].hint
    assert len(sends(store, run)) == 1


# ---- fix round 1 (task 16 review) ---------------------------------------------------


def _resume_on(run, nav, other: str):
    seen = []
    for o in (conv(EMPTY, "06 12 34 56 78"), obs(POP), conv(FILLED, other)):
        a = run.next_step(o)
        seen.append((a.type, a.source))
        run.report(Outcome(ok=True))
    return seen


def test_ai_recipe_resumed_on_another_instance_is_rechecked(atlas_factory, store):
    """Review probe: type served on 06 12…, popup, the conversation returns on
    07 77…: the send is never served blindly."""
    nav = FakeNavigator(
        [
            conversation(),
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
            resp("Conversation", actions=[BACK]),
        ]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "ab"}
    )
    seen = _resume_on(run, nav, "07 77 77 77 77")
    assert seen[2] == ("back", "ai") and HINT in nav.requests[-1].hint
    assert sends(store, run) == []


def test_replayed_recipe_resumed_on_another_instance_is_rechecked(atlas_factory, store):
    learn(
        atlas_factory(FakeNavigator([conversation()])),
        contact="0612345678",
        title="06 12 34 56 78",
    )
    nav = FakeNavigator(
        [
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
            resp("Conversation", actions=[BACK]),
        ]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "ab"}
    )
    seen = _resume_on(run, nav, "07 77 77 77 77")
    assert seen[0] == ("type_text", "atlas")
    assert seen[2] == ("back", "ai") and HINT in nav.requests[-1].hint
    assert sends(store, run) == []


def test_ai_recipe_continuation_on_another_instance_is_rechecked(atlas_factory, store):
    """Same screen, no obstacle: the instance changed between two steps."""
    nav = FakeNavigator([conversation(), resp("Conversation", actions=[BACK])])
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "ab"}
    )
    assert run.next_step(conv(EMPTY, "06 12 34 56 78")).source == "ai"
    run.report(Outcome(ok=True))
    a = run.next_step(conv(FILLED, "07 77 77 77 77"))
    assert (a.type, a.source) == ("back", "ai") and HINT in nav.requests[-1].hint


def test_serve_only_recipe_repaired_never_overwrites_the_first_visit_recipe(
    atlas_factory, store, monkeypatch
):
    """Review probe (R1): a serve-only recipe whose selector needs repair."""
    from adb_atlas.engine import serve

    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[ai_type(EDIT, "{message}"), ai_tap(SEND)]),
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[ai_type(EDIT, "{message}"), ai_tap(SEND)]),
            resp("Conversation", actions=[BACK]),  # the repair answer
        ]
    )
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    for o in (LIST, EMPTY, FILLED, LIST, EMPTY):
        a = run.next_step(obs(o))
        run.report(Outcome(ok=True))
    conv_screen = a.screen_id
    monkeypatch.setattr(serve, "resolve_first", lambda *a, **k: None)
    b = run.next_step(obs(FILLED))
    assert b.type == "back" and nav.requests[-1].hint == "selector not found"
    recipe = [s["type"] for s in active(store, conv_screen)["recipe"]]
    assert recipe == ["type_text", "tap"]


def test_group_conversation_never_proves_one_contact(atlas_factory, store):
    """A known node must show exactly the value: 'Paul, Marie et Jean' ≠ Paul."""
    learn(atlas_factory(FakeNavigator([conversation()])), contact="Paul", title="Paul")
    nav = FakeNavigator([resp("Conversation", actions=[BACK])])
    run = atlas_factory(nav).start_run("d", GOAL, {"contact": "Paul", "message": "z"})
    a = run.next_step(conv(EMPTY, "Paul, Marie et Jean"))
    assert (a.type, a.source) == ("back", "ai") and HINT in nav.requests[0].hint


def test_already_served_hint_counts_the_executed_steps(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Conversation", actions=THREE),
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Conversation", actions=[BACK]),
        ]
    )
    run = atlas_factory(nav).start_run("d", "G {message}", {"message": "ab"})
    for o in (EMPTY, FILLED, LIST, EMPTY):
        run.next_step(obs(o))
        run.report(Outcome(ok=True))
    assert "2 of 3 steps executed" in nav.requests[-1].hint


def test_scrollable_ai_element_replaced_by_the_header(atlas_factory, store):
    """The AI points at a history bubble: the non-scrollable header is used."""
    bubble = idx_of(EMPTY, rid="message_text")
    nav = FakeNavigator([conversation([ref(idx=bubble)])])
    screen = learn(
        atlas_factory(nav), contact="Julien", title="Julien", bubble="Julien"
    )
    (node,) = active(store, screen)["instance_nodes"]
    assert node["selector"]["resource_id"].endswith("conversation_title")


def test_scrollable_ai_element_without_alternative_is_dropped(atlas_factory, store):
    bubble = idx_of(EMPTY, rid="message_text")
    nav = FakeNavigator([conversation([ref(idx=bubble)])])
    # header and back button both show it: ambiguous, no single alternative
    screen = learn(
        atlas_factory(nav),
        contact="Julien",
        title="Julien",
        up="Julien",
        bubble="Julien",
    )
    (node,) = active(store, screen)["instance_nodes"]
    assert node == {"template": "{contact}", "selector": None}


def test_unresolvable_stored_node_replaced_by_the_ai_node(atlas_factory, store):
    """App update renamed the header id: the AI's element (showing the value)
    replaces the stored node, so the screen is relearned."""
    from adb_atlas.contract import Selector
    from adb_atlas.instance import InstanceNode

    screen = learn(
        atlas_factory(FakeNavigator([conversation()])),
        contact="0612345678",
        title="06 12 34 56 78",
    )
    old = active(store, screen)
    gone = InstanceNode(
        template="{contact}", selector=Selector(resource_id="x:id/gone")
    )
    store.update_policy_recipe(
        old["id"],
        [RecipeStep.model_validate(s) for s in old["recipe"]],
        instance_nodes=[gone],
    )
    nav = FakeNavigator([conversation()])
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "ab"}
    )
    a = run.next_step(conv(EMPTY, "06 12 34 56 78"))
    assert a.screen_id == screen and a.source == "ai"
    assert HINT in nav.requests[0].hint  # the stored node shows nothing
    (node,) = active(store, screen)["instance_nodes"]
    assert node["selector"]["resource_id"].endswith("conversation_title")


def test_field_role_and_choice_options_redacted(atlas_factory, store):
    import json

    from adb_atlas import Secret
    from adb_atlas.contract import MissingVariable

    secret = "hunter22"
    nav = FakeNavigator(
        [
            resp(
                "Conversation",
                actions=[
                    ai_type(EDIT, "{message}", field_role=f"code {secret}"),
                    AiAction(
                        type="need_variable",
                        missing=MissingVariable(
                            name="pick",
                            description="choix",
                            kind="choice",
                            options=[f"A {secret}", "B"],
                        ),
                    ),
                ],
            )
        ]
    )
    run = atlas_factory(nav).start_run(
        "d", "G {message}", {"message": "ab", "code": Secret(secret)}
    )
    a = run.next_step(obs(EMPTY))
    run.report(Outcome(ok=True))
    b = run.next_step(obs(FILLED))
    assert b.type == "need_variable"
    dumped = json.dumps(
        [store.run_steps(run.id), policies(store, a.screen_id)], default=str
    )
    assert secret not in dumped and "***" in dumped


def test_unverifiable_instance_continues_only_while_it_stays_the_same(
    atlas_factory, store
):
    """Header shows a name, the variable is a number: never verified, so the
    AI's recipe is served only; it continues while the same header shows (no
    AI call per step), and stops when another conversation shows."""
    nav = FakeNavigator([conversation()])
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "ab"}
    )
    assert run.next_step(conv(EMPTY, "Maman")).source == "ai"
    run.report(Outcome(ok=True))
    b = run.next_step(conv(FILLED, "Maman"))
    assert (b.type, b.source, len(nav.requests)) == ("tap", "ai", 1)
    nav = FakeNavigator(
        [
            conversation(),
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
            resp("Conversation", actions=[BACK]),
        ]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "ab"}
    )
    for o in (conv(EMPTY, "Maman"), obs(POP)):
        run.next_step(o)
        run.report(Outcome(ok=True))
    c = run.next_step(conv(FILLED, "Papa"))
    assert (c.type, c.source) == ("back", "ai") and HINT in nav.requests[-1].hint
    assert sends(store, run) == []


# ---- fix round 2 ---------------------------------------------------------------


def test_stale_stored_node_never_proves_the_same_instance(atlas_factory, store):
    """Review probe: stored node x:id/gone, header shows names ('Maman' then,
    after a popup, 'Papa'): the send is never served in Papa's conversation."""
    from adb_atlas.contract import Selector
    from adb_atlas.instance import InstanceNode

    screen = learn(
        atlas_factory(FakeNavigator([conversation()])),
        contact="0612345678",
        title="06 12 34 56 78",
    )
    old = active(store, screen)
    gone = InstanceNode(
        template="{contact}", selector=Selector(resource_id="x:id/gone")
    )
    store.update_policy_recipe(
        old["id"],
        [RecipeStep.model_validate(s) for s in old["recipe"]],
        instance_nodes=[gone],
    )
    nav = FakeNavigator(
        [
            conversation(),
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
            resp("Conversation", actions=[BACK]),
        ]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "ab"}
    )
    for o in (conv(EMPTY, "Maman"), obs(POP)):
        run.next_step(o)
        run.report(Outcome(ok=True))
    c = run.next_step(conv(FILLED, "Papa"))
    assert (c.type, c.source) == ("back", "ai") and HINT in nav.requests[-1].hint
    assert sends(store, run) == []


def test_stale_stored_node_dropped_without_an_ai_node(atlas_factory, store):
    """The stale selector never stays in the in-memory instance: template only."""
    from adb_atlas.contract import Selector
    from adb_atlas.engine.instances import Instances
    from adb_atlas.instance import InstanceNode

    gone = InstanceNode(
        template="{contact}", selector=Selector(resource_id="x:id/gone")
    )
    keep = InstanceNode(
        template="{p}",
        selector=Selector(
            resource_id="com.google.android.apps.messaging:id/conversation_title"
        ),
    )
    run = atlas_factory(FakeNavigator([])).start_run("d", GOAL, {"contact": "x"})
    from adb_atlas.engine.observe import observe

    ctx = observe(conv(EMPTY, "Maman"), store, run._config)
    out = Instances._usable_known(run, [gone, keep], ctx)
    assert out == [InstanceNode(template="{contact}"), keep]


def test_template_only_snapshot_sees_a_header_inside_a_scrollable(atlas_factory, store):
    """Unverifiable instance, no element: the snapshot covers every non-editable
    text, lists included, so another conversation is noticed."""
    nav = FakeNavigator(
        [
            conversation([ref(idx=None)]),
            resp("Popup", actions=[ai_tap(LATER)], is_obstacle=True),
            resp("Conversation", actions=[BACK]),
        ]
    )
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "ab"}
    )
    # the header and the in-list title show the same: only the list one changes
    run.next_step(conv(EMPTY, "Maman", bubble="Maman"))
    run.report(Outcome(ok=True))
    run.next_step(obs(POP))
    run.report(Outcome(ok=True))
    c = run.next_step(conv(FILLED, "Maman", bubble="Papa"))
    assert (c.type, c.source) == ("back", "ai")
    assert sends(store, run) == []


def test_template_only_snapshot_survives_typing(atlas_factory, store):
    nav = FakeNavigator([conversation([ref(idx=None)])])
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "0612345678", "message": "ab"}
    )
    run.next_step(conv(EMPTY, "Maman"))
    run.report(Outcome(ok=True))
    b = run.next_step(conv(FILLED, "Maman"))
    assert (b.type, b.source, len(nav.requests)) == ("tap", "ai", 1)
