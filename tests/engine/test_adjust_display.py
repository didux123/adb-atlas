"""Task 23, part C: a text value (month name) whose wording the AI guessed before
the control showed it, or that is not found once round a cyclic wheel."""

import pytest
from fake_date import HINT, NAMES, FakeDatePicker
from fake_wheel import play
from test_adjust_date import adjust, merci, page, start, stop

from adb_atlas.testing import FakeNavigator

ORDER = ("year", "month", "day")


def answering(device, first, *later, order=ORDER):
    """AI giving display `first` for every adjust, then `later` when asked again."""
    todo = list(later)

    def answer(req):
        if any("Merci" in e for e in req.elements):
            return merci()
        hint = req.hint or ""
        if "failed" in hint:
            return stop()
        shown = first
        if "adjust display" in hint:
            assert todo, f"asked once too often: {hint}"
            shown = todo.pop(0)
        return page(
            device, *(adjust(device, p, display=shown) for p in order),
            goal_reached=True,
        )  # fmt: skip

    return FakeNavigator(answer)


def swipes(device, part):
    return [s for s in device.swipes if s[0] == part]


def asked(nav):
    return [r.hint for r in nav.requests if "adjust display" in (r.hint or "")]


# ---- C4: the user's run -------------------------------------------------------------


@pytest.mark.parametrize("hint", [HINT, ""])  # a placeholder exposed as such, or not
def test_month_guessed_from_the_placeholder_already_right(atlas_factory, store, hint):
    device = FakeDatePicker(2016, 12, 22, touched=False, hint=hint)
    nav = answering(device, "Dec", "December")
    run = start(atlas_factory, nav, "12-12-2001", max_steps=30)
    assert play(run, device.driver(), 60)[-1].type == "done"
    assert device.submitted == (2001, 12, 12)
    assert swipes(device, "month") == []
    (hint,) = asked(nav)
    assert hint.startswith("adjust display for {birthday} part month")
    assert '"December 22, 2001"' in hint and "month 12" in hint
    assert len(nav.requests) == 3  # the page, the wording, the goal check


@pytest.mark.parametrize("hint", [HINT, ""])
def test_other_month_guessed_from_the_placeholder(atlas_factory, store, hint):
    device = FakeDatePicker(2016, 12, 22, touched=False, hint=hint)
    nav = answering(device, "Oct", "October")
    run = start(atlas_factory, nav, "03-10-1998")
    assert play(run, device.driver(), 150)[-1].type == "done"
    assert device.submitted == (1998, 10, 3)
    assert len(asked(nav)) == 1 and len(swipes(device, "month")) <= 10


@pytest.mark.parametrize("hint", [HINT, ""])
def test_month_first_reveals_then_asks(atlas_factory, store, hint):
    device = FakeDatePicker(2016, 12, 22, touched=False, hint=hint)
    answers = answering(device, "Mar", "March", order=("month", "day"))
    before = []

    def answer(req):
        if "adjust display" in (req.hint or ""):
            before.append(len(device.swipes))
        return answers.decide(req)

    nav = FakeNavigator(answer)
    run = start(atlas_factory, nav, "15/03/2016")
    assert play(run, device.driver(), 150)[-1].type == "done"
    assert device.submitted == (2016, 3, 15)
    assert before == [1]  # one move, then the wording


def test_guess_matching_the_label_is_checked_as_before(atlas_factory, store):
    device = FakeDatePicker(2016, 12, 22, touched=False)
    nav = answering(device, "December", "March")
    run = start(atlas_factory, nav, "15/03/2001")
    play(run, device.driver(), 150)
    assert device.submitted == (2001, 3, 15)
    (hint,) = asked(nav)
    assert "adjust display check" in hint


def test_wording_already_given_to_another_month_is_checked(atlas_factory, store):
    # two dates on one page: the second guess is answered with the label shown
    device = FakeDatePicker(2016, 12, 22, touched=False)

    def answer(req):
        hint = req.hint or ""
        if "failed" in hint:
            return stop()
        return page(
            device,
            adjust(device, "year"),
            adjust(device, "month", display="December"),
            adjust(device, "month", target_template="{other}", display="Mar"),
        )

    run = atlas_factory(FakeNavigator(answer), max_steps=150).start_run(
        "d", "né le {birthday} puis {other}",
        {"birthday": "22/12/2001", "other": "22/03/2001"},
    )  # fmt: skip
    play(run, device.driver(), 150)
    assert device.submitted is None


# ---- C2: once round the wheel -------------------------------------------------------


def test_wheel_gone_round_asks_the_wording_at_once(atlas_factory, store):
    device = FakeDatePicker(1997, 12, 22)
    nav = answering(device, "Mar", "March", order=("month",))
    run = start(atlas_factory, nav, "22/03/1997")
    assert play(run, device.driver(), 150)[-1].type == "done"
    assert device.submitted == (1997, 3, 22)
    (hint,) = asked(nav)
    assert '"Mar"' in hint and "not found" in hint and "December 22, 1997" in hint
    assert len(device.swipes) == 12 + 3


def test_round_is_seen_although_the_day_was_clamped(atlas_factory, store):
    # December 31 → February 28 → December 28: the same month is back
    device = FakeDatePicker(1997, 12, 31)
    nav = answering(device, "Mar", "March", order=("month",))
    run = start(atlas_factory, nav, "28/03/1997")
    play(run, device.driver(), 150)
    assert device.submitted == (1997, 3, 28)
    assert len(device.swipes) == 12 + 3


@pytest.mark.parametrize("again", ["Mar", "Mars"])
def test_no_second_tour_for_a_wording_never_shown(atlas_factory, store, again):
    device = FakeDatePicker(1997, 12, 22)
    nav = answering(device, "Mar", again, order=("month",))
    run = start(atlas_factory, nav, "22/03/1997")
    play(run, device.driver(), 150)
    assert nav.requests[-1].hint.startswith(f"adjust failed: '{again}' not found")
    assert len(device.swipes) <= 13 and device.submitted is None
    assert len(asked(nav)) == 1


class Skipping(FakeDatePicker):
    """Half a wheel moves two months, less moves one."""

    @staticmethod
    def rows(length):
        return 2 if length >= 0.3 else 1 if length >= 0.1 else 0


def test_shorter_swipes_once_a_skipped_value_is_seen(atlas_factory, store):
    device = Skipping(1997, 12, 22)
    nav = answering(device, "March", "March", order=("month",))
    run = start(atlas_factory, nav, "22/03/1997")
    assert play(run, device.driver(), 150)[-1].type == "done"
    assert device.submitted == (1997, 3, 22)
    assert len(asked(nav)) == 1


class ListPicker(FakeDatePicker):
    """Months that stop at January and December."""

    def _move(self, part, rows):
        if part == "month":
            rows = min(max(self.month + rows, 1), len(NAMES)) - self.month
        super()._move(part, rows)


def test_list_that_is_not_cyclic(atlas_factory, store):
    device = ListPicker(1997, 10, 22)
    nav = answering(device, "March", order=("month",))
    run = start(atlas_factory, nav, "22/03/1997")
    assert play(run, device.driver(), 150)[-1].type == "done"
    assert device.submitted == (1997, 3, 22) and asked(nav) == []


def test_month_not_found_after_a_round_is_not_put_off(atlas_factory, store):
    device = FakeDatePicker(1997, 12, 10)
    nav = answering(device, "Mar", "Mars")
    run = start(atlas_factory, nav, "02/03/1997")
    play(run, device.driver(), 150)
    assert nav.requests[-1].hint.startswith("adjust failed: 'Mars' not found")
    assert len(swipes(device, "month")) <= 13 and device.submitted is None
    assert swipes(device, "day") == []


def test_new_wording_may_be_asked_again_after_its_own_round(atlas_factory, store):
    # asked once for "Mar"; the page answered again brings another wrong wording
    device = FakeDatePicker(1997, 12, 10, refusals=1)
    nav = answering(device, "Mar", "March", "March", order=("month",))
    run = start(atlas_factory, nav, "10/03/1997")
    assert play(run, device.driver(), 150)[-1].type == "done"
    assert device.submitted == (1997, 3, 10) and len(asked(nav)) == 2
