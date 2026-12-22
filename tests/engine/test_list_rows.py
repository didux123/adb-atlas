"""List rows whose label is inside them (Android settings): found by that label, not
by their rank, which depends on where the scroll stopped. Seen on a real phone."""

import pytest
from dumps import index, new_atlas, node, screen, step
from helpers import ai_tap, resp

from adb_atlas.ai.schema import AiAction
from adb_atlas.contract import Selector
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.testing import FakeNavigator

EN = ["Wi-Fi", "Sound", "Display", "Battery"]


def settings(labels, locale="en-US", rid="", sub="On"):
    rows = "".join(
        node(
            "LinearLayout", rid, click=True, b=(0, i * 200, 1080, i * 200 + 190),
            kids=node(text=label, b=(50, i * 200, 900, i * 200 + 90))
            + node(text=sub, b=(50, i * 200 + 95, 900, i * 200 + 180)),
        )
        for i, label in enumerate(labels)
    )  # fmt: skip
    lst = node(
        "RecyclerView", "list", scrollable="true", b=(0, 0, 1080, 2400), kids=rows
    )
    return screen(lst, locale=locale)


def row(obs, action):
    nodes = [n for n in iter_nodes(parse_dump(obs.ui_dump)) if n.clickable]
    return next(n for n in nodes if n.bounds == action.target.bounds).children[0].text


def row_index(obs, label):
    return index(obs, text=label) - 1


def learned(obs, label, goal="G", variables=None, **kw):
    nav = FakeNavigator(
        lambda req: resp("Settings", [ai_tap(row_index(obs, label), **kw)])
    )
    atlas = new_atlas(nav)
    run = atlas.start_run("d", goal, variables or {})
    assert row(obs, step(run, obs)) == label
    run.finish("aborted")
    return atlas, nav


@pytest.mark.parametrize("rid", ["", "com.ex.app:id/row"])
def test_row_found_by_its_label_wherever_the_scroll_stopped(rid):
    atlas, nav = learned(settings(EN, rid=rid), "Display", variables=None)
    moved = settings(["Bluetooth", *EN], rid=rid, sub="Off")
    action = atlas.start_run("d", "G", {}).next_step(moved)
    assert action.source == "atlas" and row(moved, action) == "Display"
    assert len(nav.requests) == 1


def test_last_visible_row_of_its_kind_is_still_found():
    atlas, _ = learned(settings(EN, rid="com.ex.app:id/row"), "Display")
    one = settings(["Display"], rid="com.ex.app:id/row")
    atlas.config.similarity_threshold = 0.0
    action = atlas.start_run("d", "G", {}).next_step(one)
    assert action.source == "atlas" and row(one, action) == "Display"


def test_absent_row_is_never_replaced_by_another():
    atlas, nav = learned(settings(EN), "Display")
    without = settings(["Wi-Fi", "Sound", "Battery", "Storage"])
    nav._responses = lambda req: resp("Settings", [AiAction(type="back")])
    assert atlas.start_run("d", "G", {}).next_step(without).type == "back"


def test_row_in_another_language_asks_once():
    atlas, nav = learned(settings(EN), "Display")
    french = settings(["Son", "Wi-Fi", "Affichage", "Batterie"], "fr-FR")
    nav._responses = lambda req: resp("S", [ai_tap(row_index(french, "Affichage"))])
    for asked in (2, 2):
        run = atlas.start_run("d", "G", {})
        assert row(french, step(run, french)) == "Affichage"
        run.finish("aborted")
        assert len(nav.requests) == asked


def test_row_naming_a_variable_follows_its_value():
    chats = settings(["Paul", "Marie", "Zoe"])
    atlas, nav = learned(
        chats, "Paul", "Write to {contact}", {"contact": "Paul"}, positional=True
    )
    run = atlas.start_run("d", "Write to {contact}", {"contact": "Zoe"})
    assert row(chats, run.next_step(chats)) == "Zoe" and len(nav.requests) == 1


def test_positional_row_keeps_its_place():
    atlas, nav = learned(settings(["Mail 1", "Mail b", "c"]), "Mail 1", positional=True)
    later = settings(["Newest", "Mail 1", "Mail b"])
    assert row(later, atlas.start_run("d", "G", {}).next_step(later)) == "Newest"
    assert len(nav.requests) == 1


def test_recipe_stored_before_this_rule_is_checked_by_the_ai_then_repaired():
    atlas, nav = learned(settings(EN), "Display")
    policy = atlas.store.get_policy("G", 1)
    old = Selector(
        structural_path=policy.recipe[0].selectors[0].structural_path,
        class_name="android.widget.LinearLayout",
        locale="en-US",
    )
    policy.recipe[0].selectors = [old]
    atlas.store.update_policy_recipe(policy.id, policy.recipe)
    moved = settings(["Bluetooth", *EN])
    nav._responses = lambda req: resp("S", [ai_tap(row_index(moved, "Display"))])
    for obs, asked in ((moved, 2), (settings(EN), 2)):
        run = atlas.start_run("d", "G", {})
        assert row(obs, step(run, obs)) == "Display"
        run.finish("aborted")
        assert len(nav.requests) == asked
