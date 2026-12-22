"""Repair, obstacle scope, same-screen continuation, swipe, secret redaction."""

import json

from helpers import ai_tap, ai_type, idx_of, obs, read_fixture, resp
from sqlalchemy import text

from adb_atlas import Observation, Outcome, Secret
from adb_atlas.ai.schema import AiAction
from adb_atlas.engine.discover import REWORDED_HINT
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


def test_obstacle_answer_on_known_goal_screen_is_goal_scope(atlas_factory, store):
    """Task 19: a known non-obstacle screen never gets a global policy: an
    "obstacle" answer there is a goal answer."""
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
    policies = _policies(store, screen_id)
    assert {p["scope"] for p in policies} == {"goal"}  # no global policy
    assert store.get_screen(screen_id).is_obstacle is False


def test_repair_with_rejected_obstacle_claim_never_rewrites_goal_recipe(
    atlas_factory, store
):
    icon = idx_of("messages_list_3.xml", rid="conversation_icon")
    nav = FakeNavigator(
        [
            resp("Liste", actions=[ai_tap(PAUL)]),
            resp("Bannière", actions=[ai_tap(icon)], is_obstacle=True),
        ]
    )
    atlas = atlas_factory(nav)
    screen_id = _learn_row_policy(atlas)
    store.confirm_policies([store.get_policy("Ouvrir {contact}", screen_id).id])
    run = atlas.start_run("d", "Ouvrir {contact}", {"contact": "Zoé"})
    a = run.next_step(obs("messages_list_3.xml"))
    assert nav.requests[-1].hint == "selector not found"
    assert a.source == "ai" and a.target.selector.resource_id.endswith("icon")
    (goal_policy,) = _policies(store, screen_id)  # served once, nothing stored
    assert goal_policy["active"] is True
    assert len(goal_policy["recipe"][0]["selectors"]) == 1  # untouched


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
    assert nav.requests[-1].hint == REWORDED_HINT  # its texts changed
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


# ---- N-1: loops of exempt steps are caught and stuck policies penalised -----------


def test_swipe_loop_is_not_stored_forever(atlas_factory, store):
    swipe = resp("Liste", actions=[AiAction(type="swipe", direction="up")])
    nav = FakeNavigator(lambda req: swipe)
    atlas = atlas_factory(nav, max_steps=10)
    calls = []
    for device in ("d0", "d1", "d2"):
        before = len(nav.requests)
        run = atlas.start_run(device, "G", {})
        while run.status == "running":
            a = run.next_step(obs("messages_list_3.xml"))
            if a.type == "swipe":
                run.report(Outcome(ok=True))
        assert a.type == "failed" and a.reason == "max_steps"
        calls.append(len(nav.requests) - before)
    assert all(n > 0 for n in calls)  # every run had to ask the AI again
    assert any(r.hint == "loop" for r in nav.requests)
    policies = _policies(store, store.app_graph(MESSAGING)[0][0].id)
    active = [p for p in policies if p["active"]]
    assert len(active) <= 1
    # never a long all-swipe recipe: the loop guard stops extension at the threshold
    assert all(len(p["recipe"]) < 3 for p in policies)
    assert active == [] or active[0]["failure"] >= 1
    assert policies[0]["active"] is False


def test_stuck_replayed_policy_is_deactivated(atlas_factory, store):
    # a proven 2-swipe policy that never gets anywhere: two failed runs deactivate it
    nav = FakeNavigator(
        lambda req: resp(
            "Liste",
            actions=[
                AiAction(type="swipe", direction="up"),
                AiAction(type="swipe", direction="down"),  # not collapsed
            ],
        )
    )
    atlas = atlas_factory(nav, max_steps=2)

    def two_swipes(device):
        run = atlas.start_run(device, "G", {})
        run.next_step(obs("messages_list_3.xml"))
        run.report(Outcome(ok=True))
        run.next_step(obs("messages_list_3.xml"))
        run.report(Outcome(ok=True))
        return run

    two_swipes("d0").finish("aborted")  # learned and confirmed: success 1
    screen_id = store.app_graph(MESSAGING)[0][0].id
    store.confirm_policies([_policies(store, screen_id)[0]["id"]])  # success 2
    for device in ("d1", "d2"):
        run = two_swipes(device)
        assert run.next_step(obs("messages_list_3.xml")).reason == "max_steps"
    assert len(nav.requests) == 1  # runs d1, d2 replayed without the AI
    [policy] = _policies(store, screen_id)
    assert policy["failure"] == 2 and policy["active"] is False
    run = atlas.start_run("d3", "G", {})
    run.next_step(obs("messages_list_3.xml"))
    assert len(nav.requests) == 2  # a later run asks the AI again


LIST_NAMES = ("Paul", "Marie", "Julien")


def list_page(*names: str) -> Observation:
    """messages_list_3 with other contact names: same screen, different content."""
    xml = read_fixture("messages_list_3.xml")
    for i, old in enumerate(LIST_NAMES):
        xml = xml.replace(old, f"@{i}@")
    for i, new in enumerate(names):
        xml = xml.replace(f"@{i}@", new)
    return Observation(ui_dump=xml, package=MESSAGING, screen_size=(1080, 2400))


SCROLL = [
    list_page("Anne", "Bruno", "Chloé"),
    list_page("David", "Emma", "Farid"),
    list_page("Gaston", "Hélène", "Ilan"),
    list_page("Jade", "Karim", "Léa"),
]
TARGET = list_page("Mona", "Julien", "Noé")


def scroller(req):
    """Swipe until a row shows Julien, then tap it."""
    for line in req.elements:
        if 'text="Julien"' in line:
            return resp("Liste", actions=[ai_tap(int(line.split()[0][1:]))])
    return resp("Liste", actions=[AiAction(type="swipe", direction="up")])


def _walk(run, pages):
    actions = []
    for page in pages:
        actions.append(run.next_step(page))
        run.report(Outcome(ok=True))
    return actions


def test_scroll_until_visible_learned_then_replayed(atlas_factory, store):
    nav = FakeNavigator(scroller)
    atlas = atlas_factory(nav)
    goal = "Ouvrir {contact}"
    r1 = atlas.start_run("d1", goal, {"contact": "Julien"})
    learned = _walk(r1, [*SCROLL, TARGET])
    assert [a.type for a in learned] == ["swipe"] * 4 + ["tap"]
    assert not any(r.hint == "loop" for r in nav.requests)  # moving list = progress
    r1.finish("aborted")
    [policy] = _policies(store, learned[0].screen_id)
    assert [s["type"] for s in policy["recipe"]] == ["swipe", "tap"]
    assert policy["recipe"][1]["selectors"][0]["text"] == "{contact}"

    calls = len(nav.requests)
    r2 = atlas.start_run("d2", goal, {"contact": "Julien"})
    replayed = _walk(r2, [*SCROLL, TARGET])
    assert [a.type for a in replayed] == ["swipe"] * 4 + ["tap"]
    assert all(a.source == "atlas" for a in replayed)
    assert replayed[-1].target.bounds == (180, 560, 800, 620)  # the Julien row
    assert len(nav.requests) == calls  # zero AI calls
    assert _policies(store, learned[0].screen_id)[0]["failure"] == 0


def test_end_of_list_stops_scrolling_and_asks_ai(atlas_factory):
    nav = FakeNavigator(scroller)
    atlas = atlas_factory(nav)
    r1 = atlas.start_run("d1", "Ouvrir {contact}", {"contact": "Julien"})
    _walk(r1, [*SCROLL, TARGET])
    r1.finish("aborted")
    calls = len(nav.requests)
    r2 = atlas.start_run("d2", "Ouvrir {contact}", {"contact": "Zoé"})
    actions = _walk(r2, [SCROLL[0], SCROLL[1], SCROLL[1]])  # list stops moving
    assert [a.type for a in actions] == ["swipe", "swipe", "swipe"]
    assert [a.source for a in actions] == ["atlas", "atlas", "ai"]
    assert len(nav.requests) == calls + 1
    assert nav.requests[-1].hint == "selector not found"


def test_max_scrolls_bounds_rescrolling(atlas_factory):
    nav = FakeNavigator(scroller)
    atlas = atlas_factory(nav, max_scrolls=2)
    r1 = atlas.start_run("d1", "Ouvrir {contact}", {"contact": "Julien"})
    _walk(r1, [*SCROLL, TARGET])
    r1.finish("aborted")
    calls = len(nav.requests)
    r2 = atlas.start_run("d2", "Ouvrir {contact}", {"contact": "Julien"})
    actions = _walk(r2, SCROLL)  # replay swipe + 2 re-scrolls, then the AI
    assert [a.source for a in actions] == ["atlas", "atlas", "atlas", "ai"]
    assert nav.requests[-1].hint == "selector not found"
    assert len(nav.requests) == calls + 1


def test_penalty_only_hits_current_screen_policy(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    atlas = atlas_factory(nav)
    learn = atlas.start_run("d0", "G", {})
    good = learn.next_step(obs("messages_list_3.xml"))
    learn.report(Outcome(ok=True))
    learn.finish("aborted")
    nav = FakeNavigator(lambda req: resp(is_loading=True))  # screen B never saved
    atlas = atlas_factory(nav, max_steps=2)
    run = atlas.start_run("d1", "G", {})
    assert run.next_step(obs("messages_list_3.xml")).source == "atlas"
    run.report(Outcome(ok=True))
    assert run.next_step(obs("conversation_empty.xml")).type == "wait"
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "failed" and a.reason == "max_steps"
    assert _policies(store, good.screen_id)[0]["failure"] == 0


# ---- N-2: redaction never touches indexes, ids or bounds --------------------------


def test_numeric_secret_redacts_values_only():
    from adb_atlas.engine.serve import elements
    from adb_atlas.screen.parse import parse_dump

    xml = read_fixture("messages_list_3.xml").replace("09:41", "12")
    lines = elements(parse_dump(xml), {"a": Secret("12"), "b": Secret("1080")})
    by_index = {line.split(" ", 1)[0]: line for line in lines}
    assert by_index["#12"].startswith('#12 TextView text="Marie"')
    assert "[180,560,800,620]" in by_index["#12"]
    assert "[0,530,1080,730]" in by_index["#10"]
    assert 'text="***"' in by_index["#9"]
