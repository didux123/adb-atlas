"""Repair, obstacle scope, same-screen continuation, swipe, secret redaction."""

import json

from helpers import ai_tap, ai_type, idx_of, obs, read_fixture, resp
from sqlalchemy import text

from adb_atlas import Observation, Outcome, Secret
from adb_atlas.ai.schema import AiAction
from adb_atlas.knowledge.models import Base
from adb_atlas.testing import FakeNavigator

MESSAGING = "com.google.android.apps.messaging"
FAB = idx_of("messages_list_3.xml", rid="start_chat_fab")
EDIT = idx_of("conversation_empty.xml", rid="compose_message_text")
SEND = idx_of("conversation_empty.xml", rid="send_message_button_icon")
LATER = idx_of("popup_rate_app.xml", rid="button2")
PAUL = idx_of("messages_list_3.xml", text="Paul")


def _policies(store, screen_id):
    return store.screen_detail(screen_id)["policies"]


def _dump_db(store) -> str:
    out = []
    with store.engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            for row in conn.execute(text(f'SELECT * FROM "{table.name}"')):
                out.append(repr(tuple(row)))
    return "\n".join(out)


# ---- I-1: selector repair --------------------------------------------------------


def _learn_row_policy(atlas):
    run = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Paul"})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.target.selector.text == "{contact}"
    run.finish("aborted")
    return a.screen_id


def test_repair_answered_with_rel_point_replaces_policy(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(PAUL)]),
            resp("Liste", actions=[AiAction(type="tap", rel_point=(0.5, 0.2))]),
        ]
    )
    atlas = atlas_factory(nav)
    screen_id = _learn_row_policy(atlas)
    run = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Zoé"})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "tap" and a.source == "ai" and run.status == "running"
    assert a.target.rel_point == (0.5, 0.2) and a.confidence == 0.5
    policies = _policies(store, screen_id)
    assert [p["active"] for p in policies] == [False, True]
    assert policies[1]["recipe"][0]["rel_point"] == [0.5, 0.2]


def test_repair_answered_with_obstacle_saves_global_policy(atlas_factory, store):
    icon = idx_of("messages_list_3.xml", rid="conversation_icon")
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(PAUL)]),
            resp("Bannière", actions=[ai_tap(icon)], is_obstacle=True),
        ]
    )
    atlas = atlas_factory(nav)
    screen_id = _learn_row_policy(atlas)
    run = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Zoé"})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.source == "ai" and a.target.selector.resource_id.endswith("icon")
    goal_policy, global_policy = _policies(store, screen_id)
    assert goal_policy["scope"] == "goal" and goal_policy["active"] is True
    assert len(goal_policy["recipe"][0]["selectors"]) == 1  # untouched
    assert global_policy["scope"] == "global" and global_policy["goal"] is None


def test_merge_reports_the_fresh_selector(atlas_factory, store):
    icon = idx_of("messages_list_3.xml", rid="conversation_icon")
    nav = FakeNavigator(
        [resp("Liste", actions=[ai_tap(PAUL)]), resp("Liste", actions=[ai_tap(icon)])]
    )
    atlas = atlas_factory(nav)
    _learn_row_policy(atlas)
    run = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Zoé"})
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.target.selector.resource_id.endswith("conversation_icon")
    assert a.target.selector.text is None


# ---- I-2: obstacles never complete a goal ----------------------------------------


def test_global_obstacle_never_completes_goal(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Noter", actions=[ai_tap(LATER)], is_obstacle=True),
            resp("Accueil", goal_reached=True),  # goal A reached right after the popup
            resp("Liste", actions=[ai_tap(FAB)]),  # goal B continues on the list
        ]
    )
    atlas = atlas_factory(nav)
    a = atlas.start_run("d", "But A", {})
    popup = a.next_step(obs("popup_rate_app.xml"))
    a.report(Outcome(ok=True))
    assert a.next_step(obs("messages_list_3.xml")).type == "done"
    assert _policies(store, popup.screen_id)[0]["completes_goal"] is False

    b = atlas.start_run("d", "But B", {})
    tap = b.next_step(obs("popup_rate_app.xml"))
    assert tap.source == "atlas"
    b.report(Outcome(ok=True))
    nxt = b.next_step(obs("messages_list_3.xml"))
    assert nxt.type == "tap" and b.status == "running"


def test_obstacle_with_goal_reached_is_not_completing(atlas_factory, store):
    nav = FakeNavigator(
        [resp("Noter", actions=[ai_tap(LATER)], is_obstacle=True, goal_reached=True)]
    )
    run = atlas_factory(nav).start_run("d", "G", {})
    a = run.next_step(obs("popup_rate_app.xml"))
    assert _policies(store, a.screen_id)[0]["completes_goal"] is False


# ---- I-3: same-screen continuation -----------------------------------------------

SEARCH = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">\
<node index="0" text="" resource-id="" class="android.widget.FrameLayout" \
package="com.example.chat" content-desc="" checkable="false" checked="false" \
clickable="false" enabled="true" focusable="false" scrollable="false" \
long-clickable="false" password="false" selected="false" bounds="[0,0][1080,2400]">\
<node index="0" text="{query}" resource-id="com.example.chat:id/search_box" \
class="android.widget.EditText" package="com.example.chat" content-desc="" \
checkable="false" checked="false" clickable="true" enabled="true" focusable="true" \
scrollable="false" long-clickable="false" password="false" selected="false" \
bounds="[40,120][1040,240]" />\
<node index="1" text="{result}" resource-id="com.example.chat:id/result" \
class="android.widget.Button" package="com.example.chat" content-desc="" \
checkable="false" checked="false" clickable="true" enabled="true" focusable="false" \
scrollable="false" long-clickable="false" password="false" selected="false" \
bounds="[40,300][1040,420]" />\
<node index="2" text="Annuler" resource-id="com.example.chat:id/cancel" \
class="android.widget.Button" package="com.example.chat" content-desc="" \
checkable="false" checked="false" clickable="true" enabled="true" focusable="false" \
scrollable="false" long-clickable="false" password="false" selected="false" \
bounds="[40,2200][1040,2300]" /></node></hierarchy>"""


def search_obs(query: str, result: str) -> Observation:
    xml = SEARCH.replace("{query}", query).replace("{result}", result)
    return Observation(
        ui_dump=xml, package="com.example.chat", screen_size=(1080, 2400)
    )


def test_recipe_extended_on_same_screen_then_replayed(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Recherche", actions=[ai_type(1, "{contact}")]),
            resp("Recherche", actions=[ai_tap(2)]),  # results now visible
        ]
    )
    atlas = atlas_factory(nav)
    goal = "Ouvrir {contact}"
    r1 = atlas.start_run("d", goal, {"contact": "Paul"})
    typed = r1.next_step(search_obs("", "Récent : Marie"))
    r1.report(Outcome(ok=True))
    tap = r1.next_step(search_obs("Paul", "Paul"))  # same screen, field filled
    assert tap.type == "tap" and tap.source == "ai"
    assert nav.requests[-1].hint == "recipe finished, screen unchanged — what next?"
    [policy] = _policies(store, typed.screen_id)
    assert [s["type"] for s in policy["recipe"]] == ["type_text", "tap"]
    assert policy["recipe"][1]["selectors"][0]["text"] == "{contact}"
    r1.finish("aborted")

    r2 = atlas.start_run("d", goal, {"contact": "Julie"})
    a = r2.next_step(search_obs("", "Récent : Marie"))
    r2.report(Outcome(ok=True))
    b = r2.next_step(search_obs("Julie", "Julie"))
    assert (a.type, a.text, a.source) == ("type_text", "Julie", "atlas")
    assert (
        b.type == "tap"
        and b.source == "atlas"
        and b.target.bounds == (40, 300, 1040, 420)
    )
    assert len(nav.requests) == 2


# ---- I-4: swipe is exempt from "screen unchanged" --------------------------------


def test_swipe_then_tap_replays_without_failure(atlas_factory, store):
    nav = FakeNavigator(
        [resp("Liste", actions=[AiAction(type="swipe", direction="up"), ai_tap(FAB)])]
    )
    atlas = atlas_factory(nav)
    for device in ("d1", "d2"):
        run = atlas.start_run(device, "G", {})
        swipe = run.next_step(obs("messages_list_3.xml"))
        run.report(Outcome(ok=True))
        tap = run.next_step(obs("messages_list_3.xml"))  # list end: nothing moved
        assert swipe.type == "swipe" and tap.type == "tap"
        run.finish("aborted")
    assert len(nav.requests) == 1
    [policy] = _policies(store, tap.screen_id)
    assert policy["failure"] == 0 and policy["active"] is True


# ---- I-5: secrets typed into a normal field --------------------------------------


def test_secret_shown_in_field_is_redacted(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Conversation", actions=[ai_type(EDIT, "{code}")]),
            resp("Liste", actions=[ai_tap(FAB)]),
        ]
    )
    run = atlas_factory(nav).start_run("d", "Code {code}", {"code": Secret("987654")})
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    leaked = read_fixture("messages_list_3.xml").replace(
        "On se voit demain ?", "987654"
    )
    a = run.next_step(
        Observation(ui_dump=leaked, package=MESSAGING, screen_size=(1080, 2400))
    )
    assert a.type == "tap"
    sent = json.dumps([r.model_dump(mode="json") for r in nav.requests])
    assert "987654" not in sent and "***" in sent
    assert "987654" not in _dump_db(store)


# ---- M-1: transition kept across an AI "loading" answer --------------------------


def test_transition_survives_ai_loading(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(FAB)]),
            resp(is_loading=True),
            resp("Conversation", actions=[ai_type(EDIT, "{m}"), ai_tap(SEND)]),
        ]
    )
    run = atlas_factory(nav).start_run("d", "G {m}", {"m": "ab"})
    tap = run.next_step(obs("messages_list_3.xml"))
    run.report(Outcome(ok=True))
    assert run.next_step(obs("compose_no_ids.xml")).type == "wait"
    conv = run.next_step(obs("conversation_empty.xml"))
    _, transitions = store.app_graph(MESSAGING)
    assert [(t["from_screen"], t["to_screen"]) for t in transitions] == [
        (tap.screen_id, conv.screen_id)
    ]
