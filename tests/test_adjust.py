"""Task 22: pure helpers of `adjust` (date parts, reading values, calibration)."""

import json
from itertools import cycle

import pytest
from pydantic import ValidationError

from adb_atlas.adjust import (
    MAX_ACTIONS,
    Done,
    Failure,
    Move,
    NumericCalibrator,
    TextStepper,
    date_part,
    normalize,
    read_number,
    value_node,
    wheel_item,
)
from adb_atlas.ai.schema import AiAction
from adb_atlas.contract import Selector
from adb_atlas.recipe import AdjustSpec, NodeRef, RecipeStep
from adb_atlas.screen.parse import iter_nodes, parse_dump

# ---- date parts ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "year", "month", "day"),
    [
        ("15/03/1997", 1997, 3, 15),
        ("5/3/1997", 1997, 3, 5),
        ("1997-03-15", 1997, 3, 15),
        ("15-03-1997", 1997, 3, 15),
        ("15.03.1997", 1997, 3, 15),
        ("03/04/1997", 1997, 4, 3),  # ambiguous: day-first
        ("03/25/1997", 1997, 3, 25),  # 25 cannot be a month: month-first
        (" 1997-3-5 ", 1997, 3, 5),
    ],
)
def test_date_parts(text, year, month, day):
    assert date_part(text, "year") == year
    assert date_part(text, "month") == month
    assert date_part(text, "day") == day
    assert date_part(text, "hour") is None


def test_time_parts():
    assert date_part("14:05", "hour") == 14
    assert date_part("14:05", "minute") == 5
    assert date_part("7:30", "hour") == 7
    assert date_part("1997-03-15 14:05", "minute") == 5
    assert date_part("15/03/1997 08:45", "hour") == 8
    assert date_part("14:05", "year") is None


@pytest.mark.parametrize("text", ["32/01/2000", "15/13/1997", "abc", "25:00", ""])
def test_unparseable_dates(text):
    assert all(date_part(text, p) is None for p in ("year", "month", "day", "hour"))


def test_whole_number():
    assert date_part("3", "whole") == 3
    assert date_part("70 kg", "whole") == 70
    assert date_part("-2", "whole") == -2
    assert date_part("15/03/1997", "whole") is None  # several numbers
    assert date_part("Oct", "whole") is None


def test_read_number():
    assert read_number("2008", "year") == 2008
    assert read_number("15/03/2008", "year") == 2008  # a whole date in one node
    assert read_number("Quantité : 3", "whole") == 3
    assert read_number("Oct", "month") is None


def test_normalize():
    assert normalize("Févr.") == normalize("FEVR")
    assert normalize("  Oct  ") == "oct"
    assert normalize("Août") == "aout"


# ---- reading a wheel -------------------------------------------------------------------


def _wheel_xml(selected: int | None = None) -> str:
    items = "".join(
        f'<node class="android.widget.TextView" text="{2006 + i}" '
        f'selected="{"true" if i == selected else "false"}" '
        f'bounds="[0,{800 + i * 120}][500,{920 + i * 120}]" />'
        for i in range(5)
    )
    return (
        '<hierarchy><node class="android.widget.FrameLayout" bounds="[0,0][1080,2400]">'
        '<node class="android.widget.NumberPicker" scrollable="true" '
        f'bounds="[0,800][500,1400]">{items}</node>'
        '<node class="android.widget.TextView" text="Année" bounds="[0,100][500,200]" />'
        "</node></hierarchy>"
    )


def _find(root, cls):
    return next(n for n in iter_nodes(root) if n.class_name.endswith(cls))


def test_wheel_item_is_the_centre_one_or_the_selected_one():
    root = parse_dump(_wheel_xml())
    wheel = _find(root, "NumberPicker")
    assert wheel_item(wheel).text == "2008"
    root = parse_dump(_wheel_xml(selected=4))
    assert wheel_item(_find(root, "NumberPicker")).text == "2010"


def test_value_node_reads_the_wheel_through_the_control():
    root = parse_dump(_wheel_xml())
    wheel = _find(root, "NumberPicker")
    first_item = next(n for n in iter_nodes(wheel) if n.text == "2006")
    label = next(n for n in iter_nodes(root) if n.text == "Année")
    assert value_node(wheel, None).text == "2008"  # the value node is the wheel
    assert value_node(first_item, wheel).text == "2008"  # an item of the control
    assert value_node(label, wheel) is label  # elsewhere: read as is
    assert value_node(None, wheel).text == "2008"


# ---- calibration -----------------------------------------------------------------------


def simulate(decider, value, coarse, fine=None, limit=200):
    """Drive a decider against a fake control; returns (decision, value, moves)."""
    deltas = cycle(coarse)
    moves = []
    for _ in range(limit):
        decision = decider.step(value)
        if not isinstance(decision, Move):
            return decision, value, moves
        moves.append(decision)
        delta = next(deltas) if decision.gear == "coarse" else (fine or 0)
        value += delta * decision.sign
    raise AssertionError("no decision")


def test_calibrator_fixed_delta_with_fine_gear():
    cal = NumericCalibrator(target=1997, fine=True)
    decision, value, moves = simulate(cal, 2008, [-3], fine=-1)
    assert isinstance(decision, Done) and value == 1997
    assert [m.gear for m in moves] == ["coarse"] * 3 + ["fine"] * 2
    assert moves[1].planned == 2  # 2005 → 1999: two more coarse moves


def test_calibrator_wrong_first_direction_is_not_a_reversal():
    cal = NumericCalibrator(target=1997)
    decision, value, moves = simulate(cal, 2008, [1])
    assert isinstance(decision, Done) and value == 1997
    assert moves[0].sign == 1 and all(m.sign == -1 for m in moves[1:])
    assert cal.reversals == 0


def test_calibrator_buttons_start_toward_the_target():
    cal = NumericCalibrator(target=1, buttons=True)
    decision, value, moves = simulate(cal, 5, [1])
    assert isinstance(decision, Done) and value == 1
    assert [m.sign for m in moves] == [-1] * 4


def test_calibrator_unchanged_both_ways_fails():
    cal = NumericCalibrator(target=10)
    decision, _, moves = simulate(cal, 3, [0])
    assert decision == Failure("adjust failed: value did not change")
    assert [m.sign for m in moves] == [1, -1]


def test_calibrator_oscillation_guard():
    cal = NumericCalibrator(target=1997, fine=True)
    decision, _, _ = simulate(cal, 2008, [-3], fine=-3)
    assert isinstance(decision, Failure) and "oscillates" in decision.reason
    assert cal.reversals == 4  # the 4th is refused


def test_calibrator_action_cap():
    cal = NumericCalibrator(target=10_000)
    decision, _, moves = simulate(cal, 0, [1])
    assert isinstance(decision, Failure) and "60 actions" in decision.reason
    assert len(moves) == MAX_ACTIONS


def test_calibrator_end_of_range_stalls():
    cal = NumericCalibrator(target=50)
    value, moves = 40, 0
    decision = cal.step(value)
    while isinstance(decision, Move):
        moves += 1
        value = min(value + decision.sign, 45)  # the wheel stops at 45
        decision = cal.step(value)
    assert decision == Failure("adjust failed: value did not change")


def test_text_stepper_cyclic_and_not_found():
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]  # fmt: skip
    st = TextStepper(display="oct")
    i = 2
    decision = st.step(months[i])
    while isinstance(decision, Move):
        i = (i + decision.sign) % 12
        decision = st.step(months[i])
    assert isinstance(decision, Done) and months[i] == "Oct" and st.actions == 7
    st = TextStepper(display="Brumaire")
    i, decision = 0, st.step(months[0])
    while isinstance(decision, Move):
        i = (i + decision.sign) % 12
        decision = st.step(months[i])
    assert isinstance(decision, Failure) and "not found" in decision.reason
    assert st.actions == 12  # once round, never the 24 cap


def test_text_stepper_reverses_at_the_end_of_a_list():
    values = ["a", "b", "c", "d"]
    st = TextStepper(display="a")
    i, decision = 2, st.step("c")
    while isinstance(decision, Move):
        i = min(max(i + decision.sign, 0), 3)
        decision = st.step(values[i])
    assert isinstance(decision, Done) and st.reversals == 1


# ---- models ----------------------------------------------------------------------------


def test_ai_adjust_requires_its_fields():
    AiAction(type="adjust", control_index=1, value_index=1, target_template="{d}")
    AiAction(
        type="adjust", value_index=1, inc_index=2, dec_index=3, target_template="{d}"
    )
    with pytest.raises(ValidationError):
        AiAction(type="adjust", control_index=1, target_template="{d}")
    with pytest.raises(ValidationError):
        AiAction(type="adjust", value_index=1, target_template="{d}")
    with pytest.raises(ValidationError):
        AiAction(type="adjust", value_index=1, inc_index=2, target_template="{d}")
    with pytest.raises(ValidationError):
        AiAction(type="adjust", control_index=1, value_index=1)
    with pytest.raises(ValidationError):
        AiAction(
            type="adjust", control_index=1, value_index=1, target_template="{d}",
            part="week",
        )  # fmt: skip


def test_display_is_never_dumped():
    ref = NodeRef(selector=Selector(resource_id="w"))
    step = RecipeStep(
        type="adjust",
        adjust=AdjustSpec(
            target_template="{birthday}", part="month", value=ref, display="Oct"
        ),
    )
    assert step.adjust.display == "Oct"  # in memory, this run
    dumped = json.dumps(step.model_dump(mode="json"))
    assert "Oct" not in dumped and "display" not in dumped
    assert RecipeStep.model_validate(step.model_dump()).adjust.display is None
