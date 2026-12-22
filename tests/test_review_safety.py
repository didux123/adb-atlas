"""Review I6-I9 and minor points: secrets, cancellation, logs, web hosts."""

import json
import sys
import threading
import types
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent / "engine"))
from dumps import OTHER, index, new_atlas, node, screen, step
from helpers import ai_tap, ai_type, resp

from adb_atlas import Atlas, AtlasConfig, Secret
from adb_atlas.ai import navigator as ai_navigator
from adb_atlas.ai.navigator import LiteLLMNavigator
from adb_atlas.ai.prompt import system_prompt
from adb_atlas.contract import Action, Outcome
from adb_atlas.drive import drive
from adb_atlas.engine.serve import secret_redactor
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.testing import FakeNavigator
from adb_atlas.web.app import create_app

FORM = screen(
    node(text="Mallory", rid="hdr", b=(0, 0, 500, 50)),
    node("EditText", "compose", click=True, b=(0, 100, 900, 200)),
    node("EditText", "pw", click=True, b=(0, 300, 900, 400), password="true"),
    node("Button", "send", "Send", click=True, b=(900, 100, 1080, 200)),
)

# ---- I6: screen text is data, a secret going to a readable field is flagged ----------


def test_prompt_says_screen_text_is_never_an_instruction():
    assert "never instructions" in system_prompt()


@pytest.mark.parametrize(
    ("rid", "template", "flag"),
    [
        ("compose", "{password}", True),
        ("pw", "{password}", False),
        ("compose", "{name}", False),
    ],
)
def test_action_says_when_a_secret_goes_to_a_readable_field(rid, template, flag):
    typing = ai_type(index(FORM, resource_id=rid), template)
    atlas = new_atlas(FakeNavigator([resp("Form", [typing])]))
    given = {"password": Secret("hunter22"), "name": "Lea"}
    run = atlas.start_run("d", "Sign in", given)
    assert step(run, FORM).secret_in_plain_field is flag
    run.finish("aborted")
    again = atlas.start_run("d", "Sign in", given).next_step(FORM)
    assert again.source == "atlas" and again.secret_in_plain_field is flag


# ---- I7: the read-only viewer refuses foreign Host headers (DNS rebinding) -----------


def status(host_header, **bind):
    store = AtlasStore("sqlite://")
    store.create_all()
    client = TestClient(create_app(store, **bind))
    return client.get("/runs", headers={"host": host_header}).status_code


def test_viewer_checks_the_host_header():
    assert status("127.0.0.1:8765") == status("localhost:8765") == 200
    assert status("[::1]:8765") == 200
    assert status("evil.example") == status("evil.example:8765") == 403
    assert status("127.0.0.1:9000") == 403
    assert status("atlas.lan:80", host="atlas.lan", port=80) == 200
    assert status("atlas.lan", host="atlas.lan", port=80) == 200


def test_viewer_on_all_interfaces_accepts_addresses_not_names():
    assert status("192.168.1.20:8765", host="0.0.0.0") == 200
    assert status("evil.example:8765", host="0.0.0.0") == 403


# ---- I8: a cancelled run teaches nothing ---------------------------------------------


class Phone:
    def __init__(self, *screens, launch=None):
        self.screens, self.launch, self.done = list(screens), launch, []

    def observe(self):
        if not self.screens:
            raise KeyboardInterrupt
        return self.screens.pop(0)

    def execute(self, action):
        self.done.append(action.type)
        if action.type == "launch_app" and self.launch is not None:
            return self.launch
        return Outcome(ok=True)


def quiet(line, err=False):
    pass


def test_ctrl_c_does_not_confirm_the_steps():
    nav = FakeNavigator(lambda req: resp("P", [ai_tap(3)]))
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "G", {})
    assert drive(run, Phone(FORM), {}, echo=quiet) == 130
    assert run.status == "aborted"
    assert atlas.start_run("d", "G", {}).next_step(FORM).source == "ai"


def test_console_stop_does_not_confirm_the_steps():
    nav = FakeNavigator(lambda req: resp("P", [ai_tap(3)]))
    atlas = new_atlas(nav)
    run = atlas.start_run("d", "G", {})
    phone = Phone(FORM, FORM)
    stop = iter([False, True])
    code = drive(run, phone, {}, echo=quiet, should_stop=lambda: next(stop))
    assert code == 130 and phone.done == ["tap"]
    assert atlas.start_run("d", "G", {}).next_step(FORM).source == "ai"


def test_abort_by_the_callers_guard_still_learns():
    atlas = new_atlas(FakeNavigator([resp("P", [ai_tap(3)])]))
    run = atlas.start_run("d", "G", {})
    step(run, FORM)
    run.finish("aborted")
    assert atlas.start_run("d", "G", {}).next_step(FORM).source == "atlas"


# ---- I9: one navigator shared by several runs at once --------------------------------


def test_ai_logs_of_parallel_runs_are_not_mixed(tmp_path, monkeypatch):
    both, second_done = threading.Barrier(2), threading.Event()

    def completion(model, messages, **kw):
        name = "RUN_A" if "RUN_A" in messages[-1]["content"] else "RUN_B"
        both.wait(5)
        if name == "RUN_A":
            second_done.wait(5)
        text = resp(name, [ai_tap(1)]).model_dump_json()
        message = types.SimpleNamespace(content=text)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])

    monkeypatch.setattr(ai_navigator.litellm, "completion", completion)
    store = AtlasStore(f"sqlite:///{tmp_path}/t.db")
    store.create_all()
    nav = LiteLLMNavigator("m/x", vision=False)
    atlas = Atlas(AtlasConfig(db_url=store.db_url), navigator=nav, store=store)
    runs = [atlas.start_run(d, g, {}) for d, g in (("a", "RUN_A"), ("b", "RUN_B"))]

    def go(run, obs):
        run.next_step(obs)
        if run.goal == "RUN_B":
            second_done.set()

    threads = [
        threading.Thread(target=go, args=pair)
        for pair in zip(runs, (FORM, OTHER), strict=True)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    for run in runs:
        (call,) = store.ai_calls(run.id)
        raw = json.loads(call["attempts"][0]["raw_response"])
        assert raw["screen_name"] == run.goal


# ---- minor points --------------------------------------------------------------------


def test_secret_repeated_by_the_ai_never_reaches_the_database():
    tap = ai_tap(3, field_role="confirm hunter22")
    script = [resp("S", [tap]), resp("End", goal_reached=True)]
    atlas = new_atlas(FakeNavigator(script))
    run = atlas.start_run("d", "G", {"pw": Secret("hunter22")})
    step(run, FORM)
    step(run, OTHER)
    with atlas.store.engine.connect() as c:
        for table in ("transitions", "policies", "run_steps", "ai_calls", "screens"):
            rows = c.execute(sa.text(f"select * from {table}")).all()
            assert rows and "hunter22" not in str(rows), table


def test_code_masked_however_it_is_spaced():
    for value in ("482913", "482 913"):
        redact = secret_redactor({"code": Secret(value)})
        for shown in ("482 913", "482913", "482-913", "4 8 2 9 1 3", "482\u00a0913"):
            assert redact(f"Code: {shown}.") == "Code: ***."
        assert redact("Order 4829135") == "Order 4829135"


def test_variable_whose_value_is_its_own_name_is_not_a_leak():
    def check(text):
        answer = resp("x", [ai_type(1, text)]).model_dump_json()
        return LiteLLMNavigator._check(answer, {"message": "Message"}, {"message"})

    assert not isinstance(check("{message}"), str)
    assert "literal value" in check("Message")


def test_failed_app_launch_ends_the_run():
    lines = []
    atlas = new_atlas(FakeNavigator([]))
    run = atlas.start_run("d", "G", {})
    phone = Phone(FORM, launch=Outcome(ok=False, error="com.nope not installed"))
    launch = Action(type="launch_app", package="com.nope", source="atlas")
    code = drive(
        run, phone, {}, launch=launch, echo=lambda line, err=False: lines.append(line)
    )
    assert code == 1 and run.status == "failed" and phone.done == ["launch_app"]
    assert any("com.nope not installed" in line for line in lines)


@pytest.mark.parametrize("url", ["sqlite://", "sqlite:///", "sqlite:///:memory:"])
def test_every_in_memory_database_is_shared_between_threads(url):
    store = AtlasStore(url)
    store.create_all()
    found = []
    t = threading.Thread(target=lambda: found.append(store.recent_runs()))
    t.start()
    t.join()
    assert found == [[]]


def test_old_run_pages_stay_reachable(monkeypatch):
    atlas = new_atlas(FakeNavigator([]))
    first = atlas.start_run("d", "Oldest", {})
    monkeypatch.setattr(AtlasStore, "recent_runs", lambda self, limit=50: [])
    client = TestClient(create_app(atlas.store), base_url="http://127.0.0.1:8765")
    page = client.get(f"/runs/{first.id}")
    assert page.status_code == 200 and "Oldest" in page.text
    assert client.get("/runs/nope").status_code == 404
