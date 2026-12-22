"""Task 22, fix round 1: `adjust` on a birthdate page as measured on a real phone
(childless wheels, value in a separate editable field), values re-read before the
form is submitted."""

import json

import pytest
from fake_date import HINT, NAMES, FakeDatePicker
from fake_wheel import index, play
from helpers import ai_tap, resp
from sqlalchemy import select

from adb_atlas.ai.schema import AiAction
from adb_atlas.knowledge.models import Policy
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.testing import FakeNavigator

GOAL = "Créer un compte né le {birthday}"


def adjust(device: FakeDatePicker, part: str, **kw) -> AiAction:
    wheel = next(
        n.index
        for n in iter_nodes(parse_dump(device.xml()))
        if n.content_desc == f"Roue {part}"
    )
    fields = {
        "control_index": wheel,
        "value_index": index(device, "field"),
        "target_template": "{birthday}",
        "part": part,
    }
    return AiAction(type="adjust", **{**fields, **kw})


def page(device, *actions, submit=True, **kw):
    end = [ai_tap(index(device, "submit"))] if submit else []
    return resp("Anniversaire", actions=[*actions, *end], **kw)


def parts(device, order, month_display):
    return [
        adjust(device, p, **({"display": month_display} if p == "month" else {}))
        for p in order
    ]


def merci():
    return resp("Merci", goal_reached=True)


def stop():
    return resp("Anniversaire", impossible_reason="stop")


def start(atlas_factory, nav, birthday, **kw):
    kw = {"max_steps": 150, **kw}
    return atlas_factory(nav, **kw).start_run("d", GOAL, {"birthday": birthday})


def kinds(actions):
    return [a.type for a in actions]


# ---- the real page (R1, R2, R3, R4) --------------------------------------------------


def test_whole_date_from_the_placeholder(atlas_factory, store):
    device = FakeDatePicker(touched=False)
    answer = page(
        device, *parts(device, ("year", "month", "day"), "March"), goal_reached=True
    )
    nav = FakeNavigator([answer, merci()])
    run = start(atlas_factory, nav, "15/03/1997")
    actions = play(run, device.driver(), 150)
    assert actions[-1].type == "done"
    assert device.submitted == (1997, 3, 15)
    assert len(nav.requests) == 2
    assert not any(c[0] == "send_keys" for c in device.calls)  # read, never typed
    assert not any(c[0] == "click" and 500 <= c[2] <= 640 for c in device.calls)
    # a fine swipe covers the centred half of the wheel
    fine = next(a for a in actions if a.type == "swipe" and "month" in a.reason)
    assert fine.target.bounds == (100, 1066, 260, 1200)
    with store._sessions() as s:
        stored = json.dumps([p.recipe for p in s.scalars(select(Policy))])
    assert "March" not in stored and "1997" not in stored


def test_replay_asks_only_for_the_month_name(atlas_factory, store):
    device = FakeDatePicker(touched=False)
    order = ("year", "month", "day")
    answer = page(device, *parts(device, order, "March"), goal_reached=True)
    run = start(atlas_factory, FakeNavigator([answer, merci()]), "15/03/1997")
    play(run, device.driver(), 150)
    again = FakeDatePicker(touched=False)
    nav = FakeNavigator([page(again, *parts(again, order, "August"))])
    run2 = start(atlas_factory, nav, "2001-08-31")
    assert play(run2, again.driver(), 150)[-1].type == "done"
    assert again.submitted == (2001, 8, 31)
    assert [r.hint for r in nav.requests] == [
        "adjust display for {birthday} part month"
    ]
    # the AI sees the month as written in the field, not the placeholder
    assert any("December 22, 2001" in e for e in nav.requests[0].elements)


def test_replay_of_numeric_parts_needs_no_ai(atlas_factory, store):
    device = FakeDatePicker(touched=False)
    answer = page(
        device, adjust(device, "year"), adjust(device, "day"), goal_reached=True
    )
    run = start(atlas_factory, FakeNavigator([answer, merci()]), "15/03/1997")
    play(run, device.driver(), 150)
    again = FakeDatePicker(touched=False)
    nav = FakeNavigator([])
    run2 = start(atlas_factory, nav, "02/05/2013")
    assert play(run2, again.driver(), 150)[-1].type == "done"
    assert again.submitted == (2013, 12, 2) and nav.requests == []


@pytest.mark.parametrize("hint", [HINT, ""])
def test_value_still_unreadable_after_one_trial(atlas_factory, store, hint):
    device = FakeDatePicker(frozen=True, hint=hint)
    nav = FakeNavigator([page(device, adjust(device, "year")), stop()])
    run = start(atlas_factory, nav, "15/03/1997")
    play(run, device.driver())
    assert len(device.swipes) == 1
    assert nav.requests[1].hint.startswith("adjust failed: value not readable")
    assert device.submitted is None


def test_display_written_otherwise_is_not_found(atlas_factory, store):
    device = FakeDatePicker(1997, 12, 22)
    nav = FakeNavigator([page(device, adjust(device, "month", display="Mar")), stop()])
    run = start(atlas_factory, nav, "15/03/1997")
    play(run, device.driver())
    assert nav.requests[1].hint == "adjust failed: 'Mar' not found"
    assert device.submitted is None


def test_day_is_never_taken_for_the_month(atlas_factory, store):
    # "March 5, 1997" and target month 5: not reached
    device = FakeDatePicker(1997, 3, 5)
    answer = page(device, adjust(device, "month", display="May"), goal_reached=True)
    run = start(atlas_factory, FakeNavigator([answer, merci()]), "05/05/1997")
    play(run, device.driver())
    assert device.submitted == (1997, 5, 5)


def test_password_value_node_is_invalid(atlas_factory, store):
    device = FakeDatePicker(password=True)
    nav = FakeNavigator([page(device, adjust(device, "year")), stop()])
    run = start(atlas_factory, nav, "15/03/1997")
    play(run, device.driver())
    assert "password" in nav.requests[1].hint
    assert device.swipes == []


def test_value_node_become_a_password_field_is_never_read(atlas_factory, store):
    device = FakeDatePicker()
    nav = FakeNavigator([page(device, adjust(device, "year")), stop()])
    run = start(atlas_factory, nav, "15/03/1997")
    drv = device.driver()
    run.next_step(drv.observe())
    device.password = True
    run.next_step(drv.observe())
    assert "password" in nav.requests[1].hint


def test_prompt_and_schema_describe_the_value_node():
    from adb_atlas.ai.prompt import system_prompt

    text = system_prompt()
    assert "never a password field" in text
    assert "exactly as it is written" in text
    assert "year, then month, then day" in text
    assert "the non-editable element showing the current value" not in text
    assert not any(name in text for name in NAMES)
