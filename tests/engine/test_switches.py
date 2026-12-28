"""A switch or a box is tapped again only in the state it was learned in. Seen on a
real device: "make sure alerts are on" switched off alerts that were on already."""

import pytest
from dumps import new_atlas, node, screen, step
from helpers import ai_tap, resp

from adb_atlas.engine.discover import REWORDED_HINT
from adb_atlas.testing import FakeNavigator


def settings(on, inside):
    """A switch, alone or inside the clickable row that shows its label."""
    box = {"checkable": "true", "checked": str(on).lower()}
    if inside:
        kids = node(text="Alerts", b=(0, 0, 500, 100)) + node(
            "Switch", b=(800, 0, 900, 100), **box
        )
        alerts = node("LinearLayout", "row", click=True, b=(0, 0, 1080, 100), kids=kids)
    else:
        alerts = node(
            "Switch", "alerts", "Alerts", click=True, b=(0, 0, 1080, 100), **box
        )
    return screen(
        alerts,
        node("Button", "help", "Help", click=True, b=(0, 200, 1080, 300)),
        node("Button", "more", "More", click=True, b=(0, 400, 1080, 500)),
    )


@pytest.mark.parametrize("inside", [False, True])
def test_a_switch_in_the_other_state_is_left_to_the_ai(inside):
    def brain(req):
        if any("checked" in e.split() for e in req.elements):
            return resp("Alerts", goal_reached=True)
        return resp("Alerts", [ai_tap(0)], goal_reached=True)

    nav = FakeNavigator(brain)
    atlas = new_atlas(nav)
    off, on = settings(False, inside), settings(True, inside)
    for asked in (2, 2):
        run = atlas.start_run("d", "Alerts on", {})
        assert step(run, off).type == "tap"
        assert step(run, on).type == "done"
        assert len(nav.requests) == asked
    assert step(atlas.start_run("d", "Alerts on", {}), on).type == "done"


def test_a_switch_that_turned_is_told_as_done():
    """Told "screen unchanged", an AI turned the switch back (seen on an emulator)."""
    nav = FakeNavigator(
        [resp("Alerts", [ai_tap(0)]), resp("Alerts", goal_reached=True)]
    )
    run = new_atlas(nav).start_run("d", "Alerts on", {})
    assert step(run, settings(False, False)).type == "tap"
    assert step(run, settings(True, False)).type == "done"
    assert nav.requests[-1].hint == REWORDED_HINT
    assert nav.requests[-1].history == ['Alerts: tap "Alerts" (was off)']
