"""Task 22, fix round 4: one control reused for two values (start / end tabs
sharing the wheels, one +/- pair acting on the selected field) is no correction;
a correction designating another node of the same control is one."""

import pytest
from fake_date import APP, SUBMIT, WHEELS, FakeDatePicker, _n
from fake_wheel import index, play
from helpers import ai_tap
from sqlalchemy import select
from test_adjust_date import GOAL, adjust, merci, page, stop

from adb_atlas.ai.schema import AiAction
from adb_atlas.knowledge.models import Policy
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.testing import FakeNavigator


class Tabs(FakeDatePicker):
    """ "start" and "end" tabs sharing the wheels and the field."""

    def __init__(self, **kw):
        super().__init__(2023, 3, 10, **kw)
        self.tab, self.other = "end", (2023, 3, 10)

    def xml(self):
        xml = super().xml()
        if self.submitted:
            return xml
        tabs = ""
        for i, name in enumerate(("start", "end")):
            node = _n("Button", (100 + i * 400, 200, 400 + i * 400, 300), rid=name,
                      text=name, clickable=True)  # fmt: skip
            tabs += node.replace(
                " />", f' selected="{str(self.tab == name).lower()}" />'
            )
        return xml.replace("</node></hierarchy>", tabs + "</node></hierarchy>")

    def click(self, x, y):
        if self.submitted or y > 300:
            before = self.submitted
            super().click(x, y)
            if self.submitted and not before:
                pair = (self.date, self.other)
                self.submitted = pair if self.tab == "start" else pair[::-1]
            return
        tab = "start" if x < 450 else "end"
        if tab != self.tab:
            self.tab, shown = tab, self.date
            (self.year, self.month, self.day), self.other = self.other, shown


class Clock(FakeDatePicker):
    """Hour and minute fields, one +/- pair acting on the selected one."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.time, self.field = {"h": 10, "m": 30}, ""

    def xml(self):
        if self.submitted:
            return super().xml()
        body = ""
        for i, name in enumerate(("h", "m")):
            node = _n("Button", (100 + i * 300, 300, 300 + i * 300, 400), rid=name,
                      text=str(self.time[name]), clickable=True)  # fmt: skip
            body += node.replace(
                " />", f' selected="{str(self.field == name).lower()}" />'
            )
        body += _n("Button", (100, 800, 300, 900), rid="plus", text="+", clickable=True)
        body += _n("Button", (400, 800, 600, 900), rid="minus", text="-",
                   clickable=True)  # fmt: skip
        body += _n("Button", SUBMIT, rid="submit", text="Continuer", clickable=True)
        return (
            '<hierarchy rotation="0"><node class="android.widget.FrameLayout" '
            f'package="{APP}" bounds="[0,0][1080,2400]">{body}</node></hierarchy>'
        )

    def click(self, x, y):
        if self.submitted:
            return
        if y <= 400:
            self.field = "h" if x < 350 else "m"
        elif y <= 900:
            if self.field and self.field not in self.stuck:
                size = 24 if self.field == "h" else 60
                step = 1 if x < 350 else -1
                self.time[self.field] = (self.time[self.field] + step) % size
        elif self.refusals:
            self.refusals -= 1
        else:
            self.submitted = (self.time["h"], self.time["m"])


def both_days(device, first="{a}", second="{b}"):
    return [
        ai_tap(index(device, "start")),
        adjust(device, "day", target_template=first),
        ai_tap(index(device, "end")),
        adjust(device, "day", target_template=second),
    ]


def clock_adjust(device, field):
    return AiAction(
        type="adjust",
        value_index=index(device, field),
        inc_index=index(device, "plus"),
        dec_index=index(device, "minus"),
        target_template="{t}",
        part="hour" if field == "h" else "minute",
    )


def both_fields(device):
    return [
        ai_tap(index(device, "h")),
        clock_adjust(device, "h"),
        ai_tap(index(device, "m")),
        clock_adjust(device, "m"),
    ]


def answers(device, first, later):
    """AI: `first`, then later[0], later[1]... (the last one again), + submit."""
    asked = []

    def answer(req):
        if any("Merci" in e for e in req.elements):
            return merci()
        asked.append(req.hint)
        n = len(asked) - 2
        if n >= 0:
            device.stuck.clear()
        actions = first if n < 0 else later[min(n, len(later) - 1)]
        return page(device, *actions, goal_reached=True)

    return FakeNavigator(answer)


def go(atlas_factory, nav, device, goal, variables, stuck=None):
    """Plays a run; `stuck` = (n, control): it stops moving after the nth tap of
    a step of the first answer."""
    run = atlas_factory(nav, max_steps=150).start_run("d", goal, variables)
    drv, steps = device.driver(), 0
    for _ in range(150):
        action = run.next_step(drv.observe())
        if action.type in ("done", "failed"):
            return action
        run.report(drv.execute(action))
        if action.type == "tap" and "adjust" not in action.reason:
            steps += 1
            if stuck and steps == stuck[0] and len(nav.requests) == 1:
                device.stuck = {stuck[1]}
    raise AssertionError("endless run")


def recipes(store):
    with store._sessions() as s:
        found = [p.recipe for p in s.scalars(select(Policy)) if p.active]
    return [
        [x["adjust"]["target_template"] if x["adjust"] else x["type"] for x in r]
        for r in found
    ]


TABS_GOAL = "Du {a} au {b}"
TABS = {"a": "13/03/2023", "b": "17/03/2023"}


def replay_tabs(atlas_factory):
    again = Tabs()
    nav = FakeNavigator(lambda req: stop())
    go(atlas_factory, nav, again, TABS_GOAL, {"a": "05/03/2023", "b": "20/03/2023"})
    return again.submitted, len(nav.requests)


@pytest.mark.parametrize("mode", ["unchanged", "unchanged twice", "second fails"])
def test_tabs_sharing_wheels_never_learned_without_the_first(
    atlas_factory, store, mode
):
    device = Tabs(refusals=["second fails", "unchanged", "unchanged twice"].index(mode))
    later, stuck = [[]], None
    if mode == "second fails":
        later = [[adjust(device, "day", target_template="{b}")]]
        stuck = (2, "day")
    nav = answers(device, both_days(device), later)
    assert go(atlas_factory, nav, device, TABS_GOAL, TABS, stuck).type == "done"
    assert device.submitted == ((2023, 3, 13), (2023, 3, 17))
    assert ["{b}", "tap"] not in recipes(store)
    submitted, asked = replay_tabs(atlas_factory)
    right = ((2023, 3, 5), (2023, 3, 20))
    assert submitted == right or (submitted is None and asked)


@pytest.mark.parametrize("mode", ["unchanged", "second fails"])
def test_buttons_shared_by_two_fields_never_learned_without_the_first(
    atlas_factory, store, mode
):
    device = Clock(refusals=int(mode == "unchanged"))
    later, stuck = [[]], None
    if mode == "second fails":
        later, stuck = [[clock_adjust(device, "m")]], (2, "m")
    nav = answers(device, both_fields(device), later)
    end = go(atlas_factory, nav, device, "Alarme {t}", {"t": "13:34"}, stuck)
    assert end.type == "done" and device.submitted == (13, 34)
    assert ["{t}", "tap"] not in recipes(store)
    again, nav = Clock(), FakeNavigator(lambda req: stop())
    again.field = "m"  # selected by default
    go(atlas_factory, nav, again, "Alarme {t}", {"t": "08:27"})
    assert again.submitted == (8, 27) or (again.submitted is None and nav.requests)


def test_shared_wheels_all_repeated_are_learned(atlas_factory, store):
    device = Tabs(refusals=1)
    whole = both_days(device)
    nav = answers(device, whole, [whole])
    assert go(atlas_factory, nav, device, TABS_GOAL, TABS).type == "done"
    assert device.submitted == ((2023, 3, 13), (2023, 3, 17))
    assert ["tap", "{a}", "tap", "{b}", "tap"] in recipes(store)
    assert replay_tabs(atlas_factory) == (((2023, 3, 5), (2023, 3, 20)), 0)


def test_one_variable_set_twice_with_the_same_wheel(atlas_factory, store):
    device = Tabs(refusals=1)
    nav = answers(device, both_days(device, "{a}", "{a}"), [[]])
    goal, values = "Le {a} seulement", {"a": "13/03/2023"}
    assert go(atlas_factory, nav, device, goal, values).type == "done"
    assert device.submitted == ((2023, 3, 13), (2023, 3, 13))
    again, nav = Tabs(), FakeNavigator(lambda req: stop())
    go(atlas_factory, nav, again, goal, {"a": "05/03/2023"})
    right = ((2023, 3, 5), (2023, 3, 5))
    assert again.submitted == right or (again.submitted is None and nav.requests)


@pytest.mark.parametrize("later", ["submit alone", "second again"])
def test_first_tab_never_set_again_on_the_second(atlas_factory, store, later):
    # the tabs set different wheels: the day of the first one is kept, but setting
    # it again now would change the second one
    device = Tabs(refusals=1)
    device.other = (2023, 8, 10)
    year = adjust(device, "year", target_template="{b}")
    first = [*both_days(device)[:3], year]
    nav = answers(device, first, [[] if later == "submit alone" else [year]])
    variables = {"a": "13/08/2023", "b": "10/03/2025"}
    assert go(atlas_factory, nav, device, TABS_GOAL, variables).type == "done"
    assert device.submitted == ((2023, 8, 13), (2025, 3, 10))
    assert recipes(store) == [["tap", "{a}", "tap", "{b}", "tap"]]


def test_first_tab_never_set_again_once_the_second_failed(atlas_factory, store):
    device = Tabs()
    device.other = (2023, 8, 10)
    year = adjust(device, "year", target_template="{b}")
    nav = answers(device, [*both_days(device)[:3], year], [[year]])
    variables = {"a": "13/08/2023", "b": "10/03/2025"}
    end = go(atlas_factory, nav, device, TABS_GOAL, variables, (2, "year"))
    assert end.type == "done"
    assert device.submitted == ((2023, 8, 13), (2025, 3, 10))
    assert ["{b}", "tap"] not in recipes(store)
    assert ["{a}", "{b}", "tap"] not in recipes(store)


# ---- a correction designating another node of the same control (P2) -----------------


class Boxed(FakeDatePicker):
    """Each wheel in a clickable container; the year has + / - buttons too."""

    def xml(self):
        xml = super().xml()
        if self.submitted:
            return xml
        for part, b in WHEELS.items():
            wheel = _n("SeekBar", b, desc=f"Roue {part}", scrollable=True)
            box = _n("LinearLayout", (b[0] - 10, b[1] - 10, b[2] + 10, b[3] + 10),
                     desc=f"Boite {part}", clickable=True)  # fmt: skip
            xml = xml.replace(wheel, box.replace(" />", f">{wheel}</node>"))
        more = _n("Button", (700, 800, 770, 900), rid="plus", text="+", clickable=True)
        more += _n("Button", (780, 800, 860, 900), rid="minus", text="-",
                   clickable=True)  # fmt: skip
        return xml.replace("</node></hierarchy>", more + "</node></hierarchy>")

    def click(self, x, y):
        if 800 <= y <= 900 and not self.submitted:
            self._move("year", 1 if x < 775 else -1)
        else:
            super().click(x, y)


@pytest.mark.parametrize("other", ["container", "buttons"])
def test_corrected_mapping_through_another_node(atlas_factory, store, other):
    device = Boxed(2004, 3, 29, stuck={"month"})
    if other == "container":
        box = next(
            n.index
            for n in iter_nodes(parse_dump(device.xml()))
            if n.content_desc == "Boite year"
        )
        nodes = {"control_index": box}
    else:
        nodes = {
            "control_index": None,
            "inc_index": index(device, "plus"),
            "dec_index": index(device, "minus"),
        }

    def mapping(template, display, **kw):
        return [
            adjust(device, "year", target_template=template, **kw),
            adjust(device, "month", target_template=template, display=display),
        ]

    nav = answers(
        device, mapping("{birthday}", "April"), [mapping("{expiry}", "May", **nodes)]
    )
    run = atlas_factory(nav, max_steps=150).start_run(
        "d", GOAL, {"birthday": "16/04/2006", "expiry": "16/05/2010"}
    )
    device.stuck = {"month"}
    actions = play(run, device.driver(), 150)
    assert actions[-1].type == "done" and len(actions) < 35
    assert device.submitted == (2010, 5, 29)
    assert recipes(store)[0] == ["{expiry}", "{expiry}", "tap"]


# ---- fix round 5 ----------------------------------------------------------------------


class Future(FakeDatePicker):
    """Refuses a year before `least`, silently or with a message."""

    least, message, refused = 2020, False, False

    def xml(self):
        xml = super().xml()
        if self.submitted or not (self.refused and self.message):
            return xml
        error = _n("TextView", (100, 1800, 980, 1900), rid="err", text="Date refusée")
        return xml.replace("</node></hierarchy>", error + "</node></hierarchy>")

    def click(self, x, y):
        if y >= SUBMIT[1] and not self.submitted and self.year < self.least:
            self.refused = True
            return
        super().click(x, y)


CARD = "Carte {birthday} {expiry}"


@pytest.mark.parametrize("message", [False, True])
@pytest.mark.parametrize("least", [2020, 1900])
def test_mapping_corrected_after_a_refused_submit_is_learned(
    atlas_factory, store, least, message
):
    def dates(device, template):
        return [adjust(device, p, target_template=template) for p in ("year", "day")]

    device = Future(2016, 3, 10)
    device.message = message
    nav = answers(device, dates(device, "{birthday}"), [dates(device, "{expiry}")])
    values = {"birthday": "13/03/2012", "expiry": "17/03/2025"}
    assert go(atlas_factory, nav, device, CARD, values).type == "done"
    assert device.submitted == (2025, 3, 17)
    for day, year in ((20, 2024), (21, 2023)):
        again = Future(2016, 3, 10)
        again.least, again.message = least, message
        nav = FakeNavigator([])
        values = {"birthday": f"0{day - 15}/03/2014", "expiry": f"{day}/03/{year}"}
        assert go(atlas_factory, nav, again, CARD, values).type == "done"
        assert again.submitted == (year, 3, day) and nav.requests == []


def test_control_set_after_another_step_of_the_answer_is_a_reuse(atlas_factory, store):
    # [start, day a, submit] refused, then [end, day b, submit]
    device = Tabs(refusals=1)
    steps = both_days(device)
    nav = answers(device, steps[:2], [steps[2:]])
    assert go(atlas_factory, nav, device, TABS_GOAL, TABS).type == "done"
    assert device.submitted == ((2023, 3, 13), (2023, 3, 17))
    assert ["tap", "{b}", "tap"] not in recipes(store)


class PlainTabs(Tabs):
    """The dump does not say which tab is selected."""

    def xml(self):
        return super().xml().replace(' selected="true"', ' selected="false"')


def test_tabs_not_shown_as_selected(atlas_factory, store):
    device = PlainTabs()
    device.tab = "start"
    whole = both_days(device)
    nav = answers(device, whole[1:], [whole[3:]])
    go(atlas_factory, nav, device, TABS_GOAL, TABS)
    assert device.submitted == ((2023, 3, 13), (2023, 3, 17))
    assert ["{b}", "tap"] not in recipes(store)


@pytest.mark.parametrize("failing", ["day", "month"])
@pytest.mark.parametrize("later", ["submit", "others"])
def test_failed_adjust_given_up_is_never_learned_without_it(
    atlas_factory, store, failing, later
):
    device = FakeDatePicker(2023, 3, 10, stuck={failing})
    first = [adjust(device, "day"), adjust(device, "month", display="May")]
    others = [a for a in first if a.part != failing] if later == "others" else []
    nav = answers(device, first, [others])
    go(atlas_factory, nav, device, GOAL, {"birthday": "13/05/2023"})
    assert recipes(store) == [["{birthday}", "{birthday}", "tap"]]
    again = FakeDatePicker(2023, 3, 10)
    nav = FakeNavigator(
        lambda r: (
            page(again, adjust(again, "month", display="August"))
            if "adjust display" in (r.hint or "")
            else stop()
        )
    )
    go(atlas_factory, nav, again, GOAL, {"birthday": "20/08/2023"})
    assert again.submitted in (None, (2023, 8, 20))


def test_failed_adjust_then_another_tab_is_not_learned(atlas_factory, store):
    device = Tabs()
    steps = both_days(device)
    nav = answers(device, steps, [steps[2:]])
    go(atlas_factory, nav, device, TABS_GOAL, TABS, (1, "day"))
    assert ["tap", "{b}", "tap"] not in recipes(store)


def test_failed_adjust_replaced_by_typing_is_learned(atlas_factory, store):
    class Typed(FakeDatePicker):
        def send_keys(self, text, clear=False):
            super().send_keys(text, clear)
            self.year, self.month, self.day = 2023, 3, 13

    device = Typed(2023, 3, 10, stuck={"day"})
    typed = AiAction(
        type="type_text",
        element_index=index(device, "field"),
        text_template="{birthday}",
    )
    nav = answers(device, [adjust(device, "day")], [[typed]])
    go(atlas_factory, nav, device, GOAL, {"birthday": "13/03/2023"})
    assert device.submitted == (2023, 3, 13)
    assert recipes(store) == [["type_text", "tap"]]


def test_first_tab_never_put_back_on_the_second(atlas_factory, store):
    # [start, day a, end, submit] refused, then [submit]: the end stays as it was
    device = Tabs(refusals=1)
    nav = answers(device, both_days(device)[:3], [[]])
    assert go(atlas_factory, nav, device, TABS_GOAL, TABS).type == "done"
    assert device.submitted == ((2023, 3, 13), (2023, 3, 10))
    assert recipes(store) == [["tap", "{a}", "tap", "tap"]]


def test_adjust_put_back_without_its_tab_is_not_learned(atlas_factory, store):
    # [start, day a, submit] refused, then [submit]: [day a, submit] is right now,
    # not in a run where the other tab is selected first
    device = Tabs(refusals=1)
    nav = answers(device, both_days(device)[:2], [[]])
    assert go(atlas_factory, nav, device, TABS_GOAL, TABS).type == "done"
    assert device.submitted == ((2023, 3, 13), (2023, 3, 10))
    assert recipes(store) == [["tap", "{a}", "tap"]]
