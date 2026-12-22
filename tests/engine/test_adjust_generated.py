"""Task 23, part A: a wheel set to a variable the run does not have yet: created
by the AI when the caller allows it, else asked to the caller."""

import json
import time

import pytest
from fake_date import NAMES, FakeDatePicker
from fake_wheel import index, play
from fastapi.testclient import TestClient
from helpers import resp
from sqlalchemy import select
from test_adjust_date import adjust, merci
from test_adjust_date import page as form

from adb_atlas import Atlas, AtlasConfig
from adb_atlas.ai.schema import AiAction, InstanceRef
from adb_atlas.console.app import create_app, parse_generate
from adb_atlas.console.runner import Console
from adb_atlas.contract import MissingVariable, ResolvableSpec, Secret
from adb_atlas.knowledge.models import AiCall, Policy
from adb_atlas.knowledge.models import Run as RunRow
from adb_atlas.testing import FakeNavigator

GOAL = "Créer un compte"
# the user's own console field, word for word
FIELD = (
    "pseudo:text:8-10 caractères, birthday:text:exemple(Dec 22 2001) "
    "l'année doit être au plus jeune 2004"
)
ORDER = ("year", "month", "day")


def page(device, *actions, generated=None, **kw):
    return form(device, *actions, **kw).model_copy(
        update={"generated": generated or {}}
    )


def wheels(device, display=None, order=ORDER, **kw):
    return [
        adjust(device, p, **kw, **({"display": display} if p == "month" else {}))
        for p in order
    ]


def signup(device, value, display, order=ORDER, learned=False):
    """AI of a run: creates the birthday, then says how its month is written."""

    def answer(req):
        hint = req.hint or ""
        if any("Merci" in e for e in req.elements):
            return merci()
        if hint.startswith("generate"):
            return page(device, generated={"birthday": value})
        if "adjust display" in hint:
            return page(device, *wheels(device, display, order))
        assert not learned, f"unexpected question: {hint}"
        return page(
            device,
            *wheels(device, display, order),
            generated={"birthday": value},
            goal_reached=True,
        )

    return FakeNavigator(answer)


def start(atlas_factory, nav, variables=None, generate=FIELD, **kw):
    return atlas_factory(nav, max_steps=150).start_run(
        "d", GOAL, variables or {}, generate=parse_generate(generate), **kw
    )


def active(store):
    with store._sessions() as s:
        return [p.recipe for p in s.scalars(select(Policy)) if p.active]


# ---- A0: created by the AI ------------------------------------------------------------


@pytest.mark.parametrize(
    "value", ["Dec 22 2001", "22 décembre 2001", "December 22, 2001", "22/12/2001"]
)
def test_created_birthday_sets_the_three_wheels(atlas_factory, store, value):
    device = FakeDatePicker(2016, 3, 10, touched=False)
    nav = signup(device, value, "December")
    run = start(atlas_factory, nav)
    assert play(run, device.driver(), 150)[-1].type == "done"
    assert device.submitted == (2001, 12, 22)
    assert run.generated == {"birthday": value}
    assert [r.hint for r in nav.requests][:1] == [None]
    stored = json.dumps(active(store))
    assert "{birthday}" in stored and "2001" not in stored


def test_replay_creates_another_date(atlas_factory, store):
    device = FakeDatePicker(2016, 3, 10)
    play(
        start(atlas_factory, signup(device, "Dec 22 2001", "December")),
        device.driver(),
        150,
    )
    again = FakeDatePicker(2016, 3, 10)
    nav = signup(again, "Aug 5 1999", "August", learned=True)
    run = start(atlas_factory, nav)
    assert play(run, again.driver(), 150)[-1].type == "done"
    assert again.submitted == (1999, 8, 5)
    assert run.generated == {"birthday": "Aug 5 1999"}
    hints = [r.hint for r in nav.requests]
    assert hints[0] == "generate birthday" and len(hints) == 2
    # no month number: the target text itself is quoted
    assert '"Aug 5 1999"' in hints[1] and "TARGET" in hints[1]


def test_display_copied_from_the_screen_is_checked_without_a_number(
    atlas_factory, store
):
    device = FakeDatePicker(2016, 3, 10)

    def answer(req):
        if any("Merci" in e for e in req.elements):
            return merci()
        shown = "December" if "display check" in (req.hint or "") else "March"
        return page(
            device,
            *wheels(device, shown),
            generated={"birthday": "Dec 22 2001"},
            goal_reached=True,
        )

    nav = FakeNavigator(answer)
    play(start(atlas_factory, nav), device.driver(), 150)
    assert device.submitted == (2001, 12, 22)
    check = next(r.hint for r in nav.requests if "display check" in (r.hint or ""))
    assert '"Dec 22 2001"' in check


def test_answer_without_the_value_makes_atlas_ask_for_it(atlas_factory, store):
    device = FakeDatePicker(2016, 3, 10)

    def answer(req):
        if any("Merci" in e for e in req.elements):
            return merci()
        if (req.hint or "").startswith("generate"):
            return page(device, generated={"birthday": "Dec 22 2001"})
        return page(device, *wheels(device, "December"), goal_reached=True)

    nav = FakeNavigator(answer)
    run = start(atlas_factory, nav)
    assert play(run, device.driver(), 150)[-1].type == "done"
    assert device.submitted == (2001, 12, 22)
    assert nav.requests[1].hint == "generate birthday"


@pytest.mark.parametrize("kind", ["password", "code"])
def test_created_secret_is_never_an_adjust_target(atlas_factory, store, kind):
    device = FakeDatePicker(2016, 3, 10)
    stop = resp("Anniversaire", impossible_reason="stop")
    nav = FakeNavigator([page(device, adjust(device, "year")), stop])
    run = start(atlas_factory, nav, generate=f"birthday:{kind}")
    play(run, device.driver())
    assert "must not reference a secret" in nav.requests[1].hint
    assert device.swipes == [] and run.generated == {}


def test_ignored_new_value_never_brings_its_display(atlas_factory, store):
    # the wheel fails; the AI unasked creates another date and shows its month
    device = FakeDatePicker(2016, 3, 10, stuck={"month"})

    def answer(req):
        hint = req.hint or ""
        if any("Merci" in e for e in req.elements):
            return merci()
        if "adjust display" in hint:
            return page(device, *wheels(device, "December"))
        if "failed" in hint:
            device.stuck.clear()
            return page(
                device,
                *wheels(device, "May"),
                generated={"birthday": "May 2 1990"},
                goal_reached=True,
            )
        return page(
            device,
            *wheels(device, "December"),
            generated={"birthday": "Dec 22 2001"},
            goal_reached=True,
        )

    run = start(atlas_factory, FakeNavigator(answer))
    play(run, device.driver(), 150)
    assert run.generated == {"birthday": "Dec 22 2001"}
    assert device.submitted == (2001, 12, 22)


class NumericMonth(FakeDatePicker):
    """Each wheel in its own label; the month as a number."""

    def xml(self):
        xml = super().xml()
        shown = f"{NAMES[self.month - 1]} {self.day}, {self.year}"
        return xml if self.submitted else xml.replace(shown, str(self.month))


def test_worded_month_on_a_numeric_wheel(atlas_factory, store):
    device = NumericMonth(2016, 3, 10)

    def answer(req):
        if any("Merci" in e for e in req.elements):
            return merci()
        return page(device, adjust(device, "month", display="12"), goal_reached=True)

    run = start(atlas_factory, FakeNavigator(answer), {"birthday": "Dec 22 2001"}, "")
    play(run, device.driver(), 150)
    assert device.submitted == (2016, 12, 10)


def test_ai_call_log_records_what_may_be_created_or_asked(atlas_factory, store):
    device = FakeDatePicker(2016, 3, 10)
    nav = signup(device, "Dec 22 2001", "December")
    run = start(
        atlas_factory,
        nav,
        resolvables=[ResolvableSpec(name="otp", kind="otp_sms", description="code")],
    )
    run.next_step(device.driver().observe())
    with store._sessions() as s:
        request = s.scalars(select(AiCall)).first().request
    assert request["generatable"][1]["name"] == "birthday"
    assert request["generatable"][1]["kind"] == "text"
    assert "2004" in request["generatable"][1]["hint"]
    assert request["resolvables"] == [
        {"name": "otp", "kind": "otp_sms", "description": "code"}
    ]


# ---- A1: asked to the caller ----------------------------------------------------------


def test_undeclared_variable_is_asked_never_invented(atlas_factory, store):
    device = FakeDatePicker(2016, 3, 10)
    nav = signup(device, "Dec 22 2001", "December")
    run = start(atlas_factory, nav, generate="")
    drv = device.driver()
    need = play(run, drv, 150)[-1]
    assert need.type == "need_variable" and need.missing.name == "birthday"
    assert need.missing.kind == "text" and not need.missing.secret
    assert "day/month/year" in need.missing.description
    assert "Anniversaire" in need.missing.description
    assert run.generated == {} and device.swipes == []
    run.provide({"birthday": "05/08/1999"})

    # the invented date's month is not used: asked again for the caller's
    def answer(req):
        if any("Merci" in e for e in req.elements):
            return merci()
        assert "adjust display" in req.hint and "month 8" in req.hint
        return page(device, *wheels(device, "August"))

    run._nav = after = FakeNavigator(answer)
    assert play(run, drv, 150)[-1].type == "done"
    assert device.submitted == (1999, 8, 5) and len(after.requests) == 2
    assert run.generated == {}
    with store._sessions() as s:
        assert s.scalars(select(RunRow)).one().variables == {"birthday": "05/08/1999"}
    # learned with the template: another run lacking it asks the same, without the AI
    again = FakeDatePicker(2016, 3, 10)
    nav2 = FakeNavigator([])
    run2 = start(atlas_factory, nav2, generate="")
    need2 = play(run2, again.driver(), 150)[-1]
    assert need2.missing == need.missing and nav2.requests == []


@pytest.mark.parametrize("password", [False, True])
def test_undeclared_typed_variable(atlas_factory, store, password):
    device = FakeDatePicker(2016, 3, 10, password=password)
    typed = AiAction(
        type="type_text",
        element_index=index(device, "field"),
        text_template="{prenom} {nom}",
        field_role="full name",
    )
    run = start(atlas_factory, FakeNavigator([page(device, typed)]), generate="")
    drv = device.driver()
    for name in ("prenom", "nom"):
        need = run.next_step(drv.observe())
        assert need.type == "need_variable" and need.missing.name == name
        assert need.missing.secret is password
        assert need.missing.kind == ("password" if password else "text")
        run.provide({name: "Zoe"})
    assert isinstance(run._variables["prenom"], Secret) is password
    assert run.next_step(drv.observe()).text == "Zoe Zoe"


def test_undeclared_file_is_asked(atlas_factory, store):
    device = FakeDatePicker(2016, 3, 10)
    push = AiAction(type="push_file", file_var="photo", field_role="profile picture")
    run = start(atlas_factory, FakeNavigator([page(device, push)]), generate="")
    need = run.next_step(device.driver().observe())
    assert need.type == "need_variable"
    assert (need.missing.name, need.missing.kind) == ("photo", "file")
    assert "profile picture" in need.missing.description


def test_undeclared_instance_is_corrected_once_then_asked(atlas_factory, store):
    device = FakeDatePicker(2016, 3, 10)
    answer = page(device, screen_instance=[InstanceRef(template="{profile}")])
    fixed = page(device)
    nav = FakeNavigator([answer, answer, fixed])
    run = start(atlas_factory, nav, generate="")
    drv = device.driver()
    need = run.next_step(drv.observe())
    assert need.type == "need_variable" and need.missing.name == "profile"
    assert "{profile}" in nav.requests[1].hint
    run.provide({"profile": "zoe"})
    assert run.next_step(drv.observe()).type == "tap"
    assert nav.requests[2].hint == "variables added"


def test_literal_target_hint_names_no_variable(atlas_factory, store):
    device = FakeDatePicker(2016, 3, 10)
    stop = resp("Anniversaire", impossible_reason="stop")
    literal = page(device, adjust(device, "year", target_template="2001"))
    nav = FakeNavigator([literal, stop])
    play(start(atlas_factory, nav), device.driver())
    hint = nav.requests[1].hint
    assert "need_variable" in hint and "birthday" not in hint


# ---- the console, end to end ------------------------------------------------------------


def wait_until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


@pytest.fixture
def console(store):
    made = []

    def make(nav, device):
        atlas = Atlas(AtlasConfig(db_url=store.db_url), navigator=nav, store=store)
        one = Console("S", lambda: atlas, device.driver)
        made.append(one)
        base = "http://127.0.0.1:8766"
        client = TestClient(create_app(one, host="127.0.0.1", port=8766), base_url=base)
        token = client.get("/").text.split('name="csrf-token" content="')[1]
        headers = {"X-CSRF-Token": token.split('"')[0], "Origin": base}

        def post(path, body):
            r = client.post(path, json=body, headers=headers)
            assert r.status_code == 200, r.text

        return one, client, post

    yield make
    for one in made:
        one.stop()
        one.wait_idle(5)


def test_console_with_the_generate_field_then_a_replay(console, store):
    for value, display, want in (
        ("Dec 22 2001", "December", (2001, 12, 22)),
        ("Aug 5 1999", "August", (1999, 8, 5)),
    ):
        device = FakeDatePicker(2016, 3, 10, touched=False)
        nav = signup(device, value, display)
        one, client, post = console(nav, device)
        body = {"goal": GOAL, "generate": FIELD, "max_steps": 150}
        post("/api/start", body)
        one.wait_idle(10)
        state = client.get("/api/state").json()
        assert state["status"] == "done", state["log"]
        assert device.submitted == want
        assert state["generated"] == [
            {"name": "birthday", "secret": False, "value": value}
        ]


def test_console_asks_the_undeclared_birthday_and_goes_on(console, store):
    device = FakeDatePicker(2016, 3, 10, touched=False)
    one, client, post = console(signup(device, "Dec 22 2001", "August"), device)
    post("/api/start", {"goal": GOAL, "max_steps": 150})
    wait_until(lambda: one.need is not None)
    need = client.get("/api/state").json()["need"]
    assert need["name"] == "birthday" and need["kind"] == "text"
    assert "day/month/year" in need["description"] and not need["secret"]
    post("/api/provide", {"name": "birthday", "value": "05/08/1999"})
    one.wait_idle(10)
    assert client.get("/api/state").json()["status"] == "done"
    assert device.submitted == (1999, 8, 5)


# ---- review of task 23 ------------------------------------------------------------------


@pytest.mark.parametrize("value", ["Aug 5 1999", "05/08/1999"])
def test_display_given_before_the_value_existed_is_asked_again(
    atlas_factory, store, value
):
    # "December" came without a date; the date is created by a later answer
    device = FakeDatePicker(2016, 3, 10)

    def answer(req):
        hint = req.hint or ""
        if any("Merci" in e for e in req.elements):
            return merci()
        if hint.startswith("generate"):
            return page(device, generated={"birthday": value})
        if "adjust display" in hint:
            return page(device, *wheels(device, "August"))
        return page(device, *wheels(device, "December"), goal_reached=True)

    nav = FakeNavigator(answer)
    play(start(atlas_factory, nav), device.driver(), 150)
    assert device.submitted == (1999, 8, 5)
    assert sum("adjust display" in (r.hint or "") for r in nav.requests) == 1


def refuse(name, value):
    """What the prompt asks for a refused text value."""
    need = MissingVariable(name=name, description="refused")
    action = AiAction(type="need_variable", missing=need)
    return resp("Anniversaire", actions=[action]).model_copy(
        update={"generated": {name: value}}
    )


class Adults(FakeDatePicker):
    """Refuses a year after 2003."""

    def click(self, x, y):
        if y < 2100 or self.submitted or self.year <= 2003:
            super().click(x, y)


def test_refused_date_is_replaced(atlas_factory, store):
    device = Adults(2016, 3, 10)

    def answer(req):
        if any("Merci" in e for e in req.elements):
            return merci()
        now = next((v.value for v in req.variables if v.name == "birthday"), None)
        if now is None:
            return page(
                device,
                *wheels(device, "December"),
                generated={"birthday": "Dec 22 2006"},
                goal_reached=True,
            )
        if now.startswith("Dec") and "adjust display" not in (req.hint or ""):
            return refuse("birthday", "Aug 5 1999")
        month = "December" if now.startswith("Dec") else "August"
        return page(device, *wheels(device, month), goal_reached=True)

    run = start(atlas_factory, FakeNavigator(answer))
    assert play(run, device.driver(), 150)[-1].type == "done"
    assert device.submitted == (1999, 8, 5)
    assert run.generated == {"birthday": "Aug 5 1999"}


class Names(FakeDatePicker):
    """The field holds a username; "lea1" is taken."""

    username = "Pseudo"

    def xml(self):
        return super().xml().replace("March 10, 2016", self.username)

    def send_keys(self, text, clear=False):
        self.username = text

    def click(self, x, y):
        if y < 2100 or self.username != "lea1":
            super().click(x, y)


def test_taken_username_is_replaced(atlas_factory, store):
    device = Names(2016, 3, 10)
    typed = AiAction(
        type="type_text", element_index=index(device, "field"), text_template="{pseudo}"
    )

    def answer(req):
        if any("Merci" in e for e in req.elements):
            return merci()
        now = next((v.value for v in req.variables if v.name == "pseudo"), None)
        if now is None:
            return page(device, typed, generated={"pseudo": "lea1"}, goal_reached=True)
        if now == "lea1":
            return refuse("pseudo", "zoe2")
        return page(device, typed, goal_reached=True)

    run = start(atlas_factory, FakeNavigator(answer))
    assert play(run, device.driver(), 60)[-1].type == "done"
    assert device.username == "zoe2" and run.generated == {"pseudo": "zoe2"}


def typed_answer(device, name):
    return page(
        device,
        AiAction(
            type="type_text",
            element_index=index(device, "field"),
            text_template=f"{{{name}}}",
        ),
        goal_reached=True,
    )


@pytest.mark.parametrize("name", ["password", "otp_sms", "otp_email"])
def test_name_of_a_secret_kind_is_asked_as_that_kind(atlas_factory, store, name):
    device = FakeDatePicker(2016, 3, 10)  # the field is not flagged as password
    run = start(atlas_factory, FakeNavigator([typed_answer(device, name)]), generate="")
    need = run.next_step(device.driver().observe()).missing
    assert (need.name, need.kind, need.secret) == (name, name, True)
    run.provide({name: "x1y2z3"})
    assert isinstance(run._variables[name], Secret)
    (stored,) = [
        x["need"] for r in active(store) for x in r if x["type"] == "type_text"
    ]
    assert (stored["kind"], stored["secret"]) == (name, True)


@pytest.mark.parametrize("kind, asked", [("password", "password"), ("code", "text")])
@pytest.mark.parametrize("created", [False, True])
def test_need_stored_for_a_generated_secret(atlas_factory, store, kind, asked, created):
    device = Names(2016, 3, 10)
    nav = FakeNavigator([typed_answer(device, "mdp"), merci()])
    run = start(atlas_factory, nav, generate=f"mdp:{kind}")
    if created:  # it exists already when the step is learned
        run._generate_local("mdp")
    assert play(run, device.driver())[-1].type == "done"
    # a later run whose caller does not let Atlas create it
    device = Names(2016, 3, 10)
    again = start(atlas_factory, FakeNavigator([]), generate="")
    need = again.next_step(device.driver().observe()).missing
    assert (need.name, need.kind, need.secret) == ("mdp", asked, True)
