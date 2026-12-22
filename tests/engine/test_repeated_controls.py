"""Controls that look alike, and pages where only a text changes. All seen with the
lab app on a real Android."""

import pytest
from dumps import index, new_atlas, node, screen, step
from helpers import ai_tap, resp

from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.testing import FakeNavigator

GOODS = ["Lamp", "Chair", "Sofa", "Table"]


def shop(goods, cart="Products", locale="en-US"):
    """One "Add" button per row, all with the same id and label."""
    rows = "".join(
        node(
            "LinearLayout", "row", b=(0, 100 + i * 200, 1080, 290 + i * 200),
            kids=node(rid="title", text=g, b=(0, 100 + i * 200, 700, 290 + i * 200))
            + node("Button", "add", "Add", click=True, b=(800, 100 + i * 200, 1080, 290 + i * 200)),
        )
        for i, g in enumerate(goods)
    )  # fmt: skip
    return screen(
        node(rid="head", text=cart, b=(0, 0, 1080, 90)),
        node("ListView", "list", scrollable="true", b=(0, 100, 1080, 2400), kids=rows),
        locale=locale,
    )


def bought(obs, action):
    nodes = list(iter_nodes(parse_dump(obs.ui_dump)))
    button = next(n for n in nodes if n.bounds == action.target.bounds)
    return button.parent.children[0].text


def add(obs, label):
    """Index of the Add button of the row showing this label."""
    return index(obs, text=label) + 1


@pytest.mark.parametrize(
    ("goal", "first", "then"),
    [("Add the sofa", "Sofa", "Sofa"), ("Add {what}", "Sofa", "Chair")],
)
def test_the_same_button_on_every_row_follows_its_row(goal, first, then):
    before, after = shop(GOODS), shop(["Rug", *GOODS[::-1]])
    nav = FakeNavigator(lambda req: resp("Shop", [ai_tap(add(before, first))]))
    atlas = new_atlas(nav)
    run = atlas.start_run("d", goal, {"what": first})
    assert bought(before, step(run, before)) == first
    run.finish("aborted")
    action = atlas.start_run("d", goal, {"what": then}).next_step(after)
    assert action.source == "atlas" and bought(after, action) == then


def test_the_button_of_a_missing_row_is_never_another_one():
    before, after = shop(GOODS), shop(["Lamp", "Chair", "Rug", "Table"])
    nav = FakeNavigator(lambda req: resp("Shop", [ai_tap(add(before, "Sofa"))]))
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "Add the sofa", {})
    step(run, before)
    run.finish("aborted")
    atlas.start_run("d", "Add the sofa", {}).next_step(after)
    assert nav.requests[-1].hint == "selector not found"


def menu(*entries):
    """A popup menu: a list that does not scroll."""
    rows = "".join(
        node("LinearLayout", click=True, b=(600, i * 100, 1000, i * 100 + 90),
             kids=node(rid="title", text=e, b=(620, i * 100, 980, i * 100 + 90)))
        for i, e in enumerate(entries)
    )  # fmt: skip
    return screen(node("ListView", b=(600, 0, 1000, 400), kids=rows))


def test_menu_entries_are_found_by_their_label():
    before = menu("Share", "Archive", "Delete")
    after = menu("Archive", "Delete", "Share")
    nav = FakeNavigator(
        lambda req: resp("Menu", [ai_tap(index(before, text="Archive") - 1)])
    )
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "Archive", {})
    step(run, before)
    run.finish("aborted")
    action = atlas.start_run("d", "Archive", {}).next_step(after)
    assert action.source == "atlas" and action.target.bounds[1] == 0


def test_a_tour_on_one_screen_is_learned_whole():
    """Next, Next, Start on the same structure: only the texts change."""

    def page(title, label):
        return screen(
            node(rid="title", text=title, b=(0, 0, 1080, 90)),
            node("Button", "next", label, click=True, b=(0, 200, 500, 300)),
            node("Button", "buy", "Buy", click=True, b=(0, 400, 500, 500)),
            node("Button", "help", "Help", click=True, b=(0, 600, 500, 700)),
        )

    tour = [page("Lists", "Next"), page("Share", "Next"), page("Sync", "Start")]
    home = page("Ready", "Refresh")
    nav = FakeNavigator(
        lambda req: (
            resp("Tour", goal_reached=True)
            if any('text="Ready"' in e for e in req.elements)
            else resp("Tour", [ai_tap(1)])
        )
    )
    atlas = new_atlas(nav)
    for asked in (4, 4):  # the replay needs no AI at all
        run = atlas.start_run("d", "Finish the tour", {})
        assert [step(run, p).type for p in tour] == ["tap"] * 3
        assert step(run, home).type == "done"
        assert len(nav.requests) == asked
        assert "is the goal reached" in nav.requests[-1].hint


@pytest.mark.parametrize(
    ("head", "worked"),
    [("Cart: Sofa", True), ("Products", False), ("Products 2", False)],
)
def test_a_changed_text_shows_the_tap_worked(head, worked):
    before = shop(GOODS)
    nav = FakeNavigator(
        lambda req: resp("Shop", [ai_tap(add(before, "Sofa"))], goal_reached=True)
    )
    run = new_atlas(nav).start_run("d", "Add the sofa", {})
    step(run, before)
    step(run, shop(GOODS, head))
    assert (nav.requests[-1].hint == "screen unchanged") is not worked
