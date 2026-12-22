"""Task 22: pure helpers of `adjust` (date parts, reading values, calibration)."""

import json
import random
from itertools import cycle

import pytest
from pydantic import ValidationError

from adb_atlas.adjust import (
    MAX_ACTIONS,
    Done,
    Failure,
    Move,
    NumericCalibrator,
    Round,
    TextStepper,
    date_part,
    display_shown,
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


def test_value_node_without_items_or_text():
    def one(cls, attrs, inner=""):
        xml = (
            '<hierarchy><node class="android.widget.FrameLayout" '
            f'bounds="[0,0][9,9]"><node class="{cls}" bounds="[0,0][9,9]" {attrs}>'
            f"{inner}</node></node></hierarchy>"
        )
        return _find(parse_dump(xml), cls)

    wheel = 'scrollable="true" content-desc="{}"'
    assert value_node(one("SeekBar", wheel.format("Day picker")), None) is None
    numbered = one("SeekBar", wheel.format("22"))
    assert value_node(numbered, None) is numbered
    label = '<node class="TextView" text="22" bounds="[0,0][9,9]" />'
    assert value_node(one("LinearLayout", "", label), None).text == "22"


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


# ---- fix round 1: combined labels --------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "part", "expected"),
    [
        ("December 22, 2016", "year", 2016),
        ("December 22, 2016", "day", 22),
        ("22 dicembre 2016", "day", 22),
        ("December 22, 2016", "month", None),  # a word: never "22"
        ("December 5, 2016", "month", None),  # never the day
        ("December 5", "month", None),
        ("December 22, 2016", "hour", None),
        ("December 22, 2016", "minute", None),
        ("December 22, 2016", "whole", None),  # several candidates
        ("December 2016", "day", None),
        ("12/2016", "month", 12),
        ("12/2016", "day", None),
        ("03/04/2008", "day", None),  # day-first or month-first?
        ("03/04/2008", "month", None),
        ("03/04/2008", "year", 2008),
        ("04/04/2008", "day", 4),
        ("15/03/2008", "month", 3),
        ("2016年12月22日", "day", None),
        ("2016年12月22日", "year", 2016),
        ("2008年", "year", 2008),
        ("2015-2016", "year", None),
        ("97", "year", None),
        ("5月", "month", 5),
        ("07", "month", 7),
        ("22", "day", 22),
        ("45", "day", None),  # not a day
        ("7:30 PM", "minute", None),
        ("14", "hour", 14),
        ("14 h", "hour", None),  # the word may be AM/PM
        ("7 PM", "hour", None),
        ("7PM", "hour", None),
        ("30 min", "minute", 30),
        ("Birthday", "year", None),
    ],
)
def test_read_number_only_when_unambiguous(text, part, expected):
    assert read_number(text, part) == expected


@pytest.mark.parametrize(
    ("display", "label", "shown"),
    [
        ("December", "December 22, 2016", True),
        ("décembre", "22 DECEMBRE 2016", True),
        ("Dec", "December 22, 2016", False),
        ("Dec.", "Dec 22, 2016", True),
        ("Oct", "Oct", True),
        ("5", "December 5, 2016", False),  # a bare number may be another part
        ("5", "5", True),
        ("...", "December 5, 2016", False),
    ],
)
def test_display_is_shown_as_whole_words(display, label, shown):
    assert display_shown(display, label) is shown


# ---- fix round 1: gears, wraps, contradictions ---------------------------------------------


def turn(decider, value, coarse, rows, lo=None, hi=None, limit=200):
    """A wheel of consecutive values lo..hi (cyclic when given): a coarse move is
    the next of `coarse`, a fine one `rows(size)`."""
    deltas = cycle(coarse)
    moves = []
    for _ in range(limit):
        decision = decider.step(value)
        if not isinstance(decision, Move):
            return decision, value, moves
        moves.append(decision)
        delta = next(deltas) if decision.gear == "coarse" else rows(decision.size)
        value += delta * decision.sign
        if lo is not None:
            value = lo + (value - lo) % (hi - lo + 1)
    raise AssertionError("no decision")


@pytest.mark.parametrize(
    "rows",
    [
        lambda size: 1 if size >= 0.7 else 0,  # half the wheel is too short
        lambda size: 2 if size >= 0.45 else 1 if size >= 0.2 else 0,  # too long
        lambda size: 2 if size >= 0.45 else 1 if size >= 0.3 else 0,  # then short
    ],
)
def test_fine_gear_finds_its_length(rows):
    cal = NumericCalibrator(target=1998, fine=True)
    decision, value, moves = turn(cal, 2023, [2], rows)
    assert isinstance(decision, Done) and value == 1998
    sizes = [m.size for m in moves if m.gear == "fine"]
    assert sizes[0] == 0.5 and 1 < len(sizes) <= 6


def test_fine_gear_sizes_are_bounded_then_disabled():
    cal = NumericCalibrator(target=2002, fine=True)
    decision, _, moves = turn(cal, 2023, [2], lambda size: 0)
    assert isinstance(decision, Failure)
    assert len({m.size for m in moves if m.gear == "fine"}) == 4
    assert not cal.fine


def test_fine_gear_kept_when_one_item_is_worth_more_than_one():
    cal = NumericCalibrator(target=45, fine=True)  # minutes 5 by 5
    decision, value, moves = turn(cal, 10, [10], lambda size: 5)
    assert isinstance(decision, Done) and value == 45
    assert {m.size for m in moves if m.gear == "fine"} == {0.5}


@pytest.mark.parametrize(
    ("start", "target", "lo", "hi"),
    [
        (59, 30, 0, 59),
        (58, 30, 0, 59),
        (12, 6, 1, 12),
        (12, 11, 1, 12),
        (31, 15, 1, 31),
        (28, 3, 1, 28),
        (9, 4, 0, 9),
        (2026, 1997, 1960, 2026),
        (0, 59, 0, 59),
        (1, 12, 1, 12),
        (6, 5, 1, 12),
    ],
)
@pytest.mark.parametrize("coarse", [[1], [2], [-2], [3, 2]])
def test_cyclic_wheel_wrap_never_corrupts_the_delta(start, target, lo, hi, coarse):
    cal = NumericCalibrator(target=target, fine=True)
    unit = 1 if coarse[0] > 0 else -1
    decision, value, moves = turn(cal, start, coarse, lambda size: unit, lo, hi)
    assert isinstance(decision, Done) and value == target
    delta = cal.delta("coarse")
    assert len(moves) == 1 or delta is None or (delta > 0) == (unit > 0)
    assert len(moves) < 60


def test_hour_beyond_a_12_hour_wheel_fails_fast():
    for start in (1, 7, 11, 12):
        cal = NumericCalibrator(target=19, fine=True)
        decision, _, moves = turn(cal, start, [2], lambda size: 1, 1, 12)
        assert isinstance(decision, Failure) and "not on this" in decision.reason
        assert len(moves) <= 20


@pytest.mark.parametrize("seed", range(40))
def test_uneven_cyclic_wheel_never_says_the_target_is_missing(seed):
    rng = random.Random(seed)
    lo, hi = rng.choice([(1, 12), (0, 23), (0, 59), (1, 31)])
    target, start = rng.randint(lo, hi), rng.randint(lo, hi)
    coarse = [rng.randint(1, 5) for _ in range(17)]
    cal = NumericCalibrator(target=target, fine=True)
    decision, value, _ = turn(cal, start, coarse, lambda size: 1, lo, hi)
    if isinstance(decision, Done):
        assert value == target
    else:
        assert "not on this" not in decision.reason


def test_contradictory_deltas_recalibrate_then_fail():
    # +3 then -3 whatever the finger does: the mean would be 0
    for coarse in ([3, -3], [3, 3, -6], [3, -3, -3, 3], [1, -1]):
        for fine in (True, False):
            cal = NumericCalibrator(target=1000, fine=fine)
            decision, _, moves = turn(cal, 0, coarse, lambda size: 0)
            assert isinstance(decision, Failure)
            assert len(moves) <= MAX_ACTIONS


def test_text_stepper_lengthens_a_fine_swipe_that_moves_nothing():
    names = ["a", "b", "c", "d", "e"]
    st = TextStepper(display="d", gear="fine")
    i, decision = 0, st.step("a")
    while isinstance(decision, Move):
        assert decision.gear == "fine"
        if decision.size >= 0.7:
            i = (i + decision.sign) % 5
        decision = st.step(names[i])
    assert isinstance(decision, Done) and names[i] == "d"


def test_text_stepper_shortens_a_fine_swipe_that_skips_items():
    names = ["a", "b", "c", "d", "e", "f"]
    st = TextStepper(display="d", gear="fine")
    i, decision = 0, st.step("a")
    while isinstance(decision, Move):
        i = (i + decision.sign * (2 if decision.size >= 0.4 else 1)) % 6
        decision = st.step(names[i])
    assert isinstance(decision, Round) and st.actions == 3  # a, c, e, a
    decision = st.again("d")  # the wording is right: one shorter move shows "b"
    while isinstance(decision, Move):
        assert decision.size < 0.4
        i = (i + decision.sign) % 6
        decision = st.step(names[i])
    assert isinstance(decision, Done) and names[i] == "d" and st.actions == 6


def test_one_wrap_is_never_counted_twice():
    # the first change was the wrap (5 → 50), found out by the next one
    cal = NumericCalibrator(target=70)
    for value in (5, 50, 43, 40):
        decision = cal.step(value)
    assert cal.wraps == [("coarse", 5, 50)]
    assert isinstance(decision, Move)


# ---- a target written with its month as a word (task 23, A0) ---------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Dec 22 2001",
        "22 décembre 2001",
        "December 22, 2001",
        "2001, 22. Dez",
        "le 22 déc. 2001",
    ],
)
def test_target_with_a_worded_month(text):
    assert date_part(text, "year") == 2001
    assert date_part(text, "day") == 22
    assert date_part(text, "month") is None  # a word: no number, no month table
    assert date_part(text, "hour") is None


@pytest.mark.parametrize(
    "text", ["22 12 2001", "Dec 45 2001", "Dec 22 2001 10:30", "Dec 2 3"]
)
def test_ambiguous_target_day_is_not_read(text):
    assert date_part(text, "day") is None
