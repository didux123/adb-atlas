"""Temporary run console (`atlas console`): no device, no real AI."""

import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_device import FakeDevice
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_cli import StubDriver, StubRun, act
from typer.testing import CliRunner

from adb_atlas import Atlas, AtlasConfig
from adb_atlas import cli as cli_mod
from adb_atlas.ai.schema import AiAction, NavigatorResponse
from adb_atlas.console.app import create_app
from adb_atlas.console.runner import Console
from adb_atlas.contract import MissingVariable, Secret
from adb_atlas.drivers.adb import AdbDriver
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.testing import FakeNavigator

FIXTURES = Path(__file__).parent / "fixtures" / "dumps"
BASE = "http://127.0.0.1:8766"
PW = "hunter2secret"
TOKEN_VAR = "tok3nvalue"
MESSAGING = "com.google.android.apps.messaging"


def dump(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def idx(name: str, rid: str) -> int:
    for n in iter_nodes(parse_dump(dump(name))):
        if n.resource_id.endswith(rid):
            return n.index
    raise LookupError(rid)


def wait_until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def resp(actions=None, goal_reached=False):
    return NavigatorResponse(
        screen_name="Login",
        screen_description="d",
        is_obstacle=False,
        actions=actions or [],
        goal_reached=goal_reached,
    )


def need_action(**kw):
    kw.setdefault("description", "mot de passe")
    return AiAction(type="need_variable", missing=MissingVariable(**kw))


class Phone(FakeDevice):
    """Typing then tapping send fills the field (with the typed text) then sends."""

    stage = 0
    typed = ""

    def dump_hierarchy(self):
        if self.stage == 1:
            return dump("conversation_filled.xml").replace(
                'text="Bonjour Paul"', f'text="{self.typed}"'
            )
        return dump("conversation_empty.xml")

    def app_current(self):
        return {"package": MESSAGING, "activity": ".C"}

    def send_keys(self, text, clear=False):
        super().send_keys(text, clear)
        self.typed = text
        self.stage = 1

    def click(self, x, y):
        super().click(x, y)
        if self.stage == 1:
            self.stage = 2


@pytest.fixture
def setup(store):
    """A console app on a fake phone for a navigator script (t.client, t.post...)."""
    made = {}

    def make(script):
        nav = FakeNavigator(script)
        atlas = Atlas(AtlasConfig(db_url=store.db_url), navigator=nav, store=store)
        phone = Phone()
        console = Console(
            "S",
            atlas_factory=lambda: atlas,
            driver_factory=lambda: AdbDriver("S", device=phone, sleep=lambda s: None),
        )
        client = TestClient(
            create_app(console, host="127.0.0.1", port=8766), base_url=BASE
        )
        page = client.get("/")
        token = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
        bodies = [page.text]

        def post(path, json=None, **headers):
            h = {"X-CSRF-Token": token, "Origin": BASE, **headers}
            r = client.post(path, json=json, headers=h)
            bodies.append(r.text)
            return r

        def state():
            r = client.get("/api/state")
            bodies.append(r.text)
            return r.json()

        made.update(console=console, phone=phone)
        return SimpleNamespace(
            client=client,
            console=console,
            phone=phone,
            post=post,
            state=state,
            bodies=bodies,
        )

    yield make
    if "console" in made:
        made["console"].stop()
        made["console"].wait_idle(5)


def password_script():
    edit = idx("conversation_empty.xml", "compose_message_text")
    send = idx("conversation_empty.xml", "send_message_button_icon")
    return [
        resp([need_action(name="pwd", kind="password")]),
        resp(
            [
                AiAction(type="type_text", element_index=edit, text_template="{pwd}"),
                AiAction(type="tap", element_index=send),
            ]
        ),
        resp(goal_reached=True),
        resp(goal_reached=True),
    ]


def db_dump(store) -> str:
    rows = []
    with store.engine.connect() as conn:
        names = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table'")
        ).scalars()
        for name in list(names):
            rows += [repr(row) for row in conn.execute(text(f'SELECT * FROM "{name}"'))]
    return "\n".join(rows)


START = {
    "goal": "Se connecter",
    "variables": [
        {"name": "user", "value": "bob", "secret": False},
        {"name": "token", "value": TOKEN_VAR, "secret": True},
    ],
}


def test_page_embeds_token_and_uses_no_external_assets(setup):
    t = setup(password_script())
    page = t.client.get("/").text
    assert 'name="csrf-token"' in page
    assert not re.search(r'(src|href)="(https?:)?//', page)
    assert t.client.get("/static/console.js").status_code == 200
    assert t.client.get("/static/console.css").status_code == 200
    assert "innerHTML" not in t.client.get("/static/console.js").text


def test_need_secret_variable_pause_provide_and_finish(setup, store):
    t = setup(password_script())
    r = t.post("/api/start", START)
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    wait_until(lambda: t.console.need is not None)
    s = t.state()
    assert s["busy"] and s["run_id"] == run_id
    assert s["need"]["name"] == "pwd" and s["need"]["secret"] is True
    assert s["need"]["kind"] == "password"
    assert s["variables"]["token"] == "***" and s["variables"]["user"] == "bob"
    assert t.post("/api/provide", {"name": "pwd", "value": PW}).status_code == 200
    t.console.wait_idle(5)
    s = t.state()
    assert not s["busy"] and s["status"] == "done" and s["need"] is None
    assert s["steps"] and any(c["model"] == "fake" for c in s["ai_calls"])
    assert ("send_keys", PW) in t.phone.calls
    assert isinstance(t.console._variables["pwd"], Secret)  # masked in every line
    everything = "\n".join(t.bodies) + db_dump(store)
    assert PW not in everything and TOKEN_VAR not in everything
    assert "***" in everything


def test_choice_need_shows_options_and_abort_ends_the_run(setup):
    script = [
        resp(
            [
                need_action(
                    name="compte",
                    kind="choice",
                    description="quel compte ?",
                    options=["perso", "pro"],
                )
            ]
        )
    ]
    t = setup(script)
    assert t.post("/api/start", {"goal": "G"}).status_code == 200
    wait_until(lambda: t.console.need is not None)
    need = t.state()["need"]
    assert need["options"] == ["perso", "pro"] and need["secret"] is False
    assert t.post("/api/start", {"goal": "G"}).status_code == 409  # one at a time
    assert t.post("/api/abort").status_code == 200
    t.console.wait_idle(5)
    s = t.state()
    assert s["status"] == "aborted" and not s["busy"]


def test_provide_without_pending_need_is_409(setup):
    t = setup(password_script())
    assert t.post("/api/provide", {"name": "pwd", "value": "x"}).status_code == 409


def test_bad_start_is_400(setup):
    t = setup(password_script())
    assert t.post("/api/start", {"goal": "  "}).status_code == 400
    r = t.post(
        "/api/start",
        {"goal": "G", "variables": [{"name": "a", "value": "1"}], "entity_vars": ["b"]},
    )
    assert r.status_code == 400 and "b" in r.json()["detail"]
    assert not t.console.busy


def test_validation_errors_never_echo_the_input(setup):
    t = setup(password_script())
    r = t.post("/api/provide", {"name": "pwd", "value": {"nested": PW}})
    assert r.status_code == 422 and PW not in r.text


def test_post_requires_csrf_token_and_same_origin(setup):
    t = setup(password_script())
    assert t.post("/api/stop", **{"X-CSRF-Token": "nope"}).status_code == 403
    r = t.client.post("/api/stop", headers={"Origin": BASE})  # no token
    assert r.status_code == 403
    assert t.post("/api/stop", Origin="http://evil.example").status_code == 403
    token = console_token(t.client)
    no_origin = t.client.post("/api/stop", headers={"X-CSRF-Token": token})
    assert no_origin.status_code == 403  # neither Origin nor Referer
    ok_referer = t.client.post(
        "/api/stop", headers={"X-CSRF-Token": token, "Referer": BASE + "/"}
    )
    assert ok_referer.status_code == 200
    assert t.post("/api/stop").status_code == 200


def test_wrong_host_is_rejected_even_for_get(setup):
    t = setup(password_script())
    assert t.client.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert (
        t.client.get("/api/t.state", headers={"Host": "evil.example"}).status_code
        == 403
    )
    assert t.client.get("/", headers={"Host": "localhost:8766"}).status_code == 200


def console_token(client):
    page = client.get("/").text
    return re.search(r'name="csrf-token" content="([^"]+)"', page).group(1)


# ---- runner without HTTP ---------------------------------------------------------


class EndlessRun(StubRun):
    id = "r1"
    status = "running"

    def next_step(self, obs):
        return act("tap")

    def finish(self, status, learn=True):
        super().finish(status)
        self.status = status


class StubAtlas:
    def __init__(self, run):
        self.run = run
        self.store = None

    def start_run(self, device_id, goal, variables, entity_vars=(), **kw):
        return self.run


class SlowDriver(StubDriver):
    def execute(self, action):
        time.sleep(0.005)
        return super().execute(action)


def test_stop_aborts_a_running_run_and_the_thread_exits():
    run = EndlessRun([])
    driver = SlowDriver()
    console = Console("S", lambda: StubAtlas(run), lambda: driver)
    console.start("G", {})
    wait_until(lambda: len(driver.executed) > 2)
    console.stop()
    console.wait_idle(5)
    assert not console.busy and run.finished == "aborted"


def test_factories_are_lazy():
    calls = []
    console = Console(
        "S", lambda: calls.append("atlas"), lambda: calls.append("driver")
    )
    assert calls == [] and not console.busy


# ---- CLI -------------------------------------------------------------------------


def test_console_command_requires_db_url(monkeypatch):
    monkeypatch.delenv("ATLAS_DB_URL", raising=False)
    r = CliRunner().invoke(cli_mod.app, ["console", "--device", "S"])
    assert r.exit_code == 1 and "ATLAS_DB_URL" in r.output


def test_console_command_serves_on_loopback_without_touching_the_phone(
    monkeypatch, tmp_path
):
    import uvicorn

    monkeypatch.setenv("ATLAS_DB_URL", f"sqlite+pysqlite:///{tmp_path}/a.db")
    seen = {}
    monkeypatch.setattr(
        uvicorn, "run", lambda app, host, port: seen.update(host=host, port=port)
    )
    monkeypatch.setattr(
        cli_mod, "make_driver", lambda serial: pytest.fail("phone touched")
    )
    monkeypatch.setattr(
        cli_mod, "make_atlas", lambda max_steps=None: pytest.fail("atlas built")
    )
    r = CliRunner().invoke(cli_mod.app, ["console", "--device", "S"])
    assert r.exit_code == 0, r.output
    assert seen == {"host": "127.0.0.1", "port": 8766}


# ---- hardening -------------------------------------------------------------------


def test_non_ascii_csrf_token_is_403_not_500(setup):
    t = setup(password_script())
    r = t.client.post(
        "/api/stop",
        headers={"Origin": BASE, "X-CSRF-Token": "é".encode()},  # raw bytes,
    )
    assert r.status_code == 403


def test_shutdown_stops_the_run_and_waits(setup):
    script = [resp([need_action(name="x", kind="text")])]
    t = setup(script)
    with TestClient(
        create_app(t.console, host="127.0.0.1", port=8766), base_url=BASE
    ) as client:
        page = client.get("/").text
        token = re.search(r'name="csrf-token" content="([^"]+)"', page).group(1)
        r = client.post(
            "/api/start",
            json={"goal": "G"},
            headers={"X-CSRF-Token": token, "Origin": BASE},
        )
        assert r.status_code == 200
        wait_until(lambda: t.console.need is not None)
    # leaving the context runs the lifespan shutdown
    assert not t.console.busy
    assert t.state()["status"] == "aborted"


def test_stop_during_need_logs_stopped_by_user(setup):
    script = [resp([need_action(name="x", kind="text")])]
    t = setup(script)
    assert t.post("/api/start", {"goal": "G"}).status_code == 200
    wait_until(lambda: t.console.need is not None)
    t.post("/api/stop")
    t.console.wait_idle(5)
    s = t.state()
    texts = [line["text"] for line in s["log"]]
    assert "stopped by user" in texts and s["status"] == "aborted"
    assert not any(x.startswith("missing variable") for x in texts)


class BoomDriver(StubDriver):
    def observe(self):
        raise RuntimeError("detail with tok3nvalue inside")


def test_console_log_has_no_exception_details():
    run = EndlessRun([])
    console = Console("S", lambda: StubAtlas(run), lambda: BoomDriver())
    console.start("G", {})
    console.wait_idle(5)
    log = [line["text"] for line in console.snapshot()["log"]]
    assert log == ["error: RuntimeError"] and run.finished == "failed"


def test_console_command_refuses_memory_sqlite(monkeypatch):
    monkeypatch.setenv("ATLAS_DB_URL", "sqlite+pysqlite:///:memory:")
    r = CliRunner().invoke(cli_mod.app, ["console", "--device", "S"])
    assert r.exit_code == 1 and ":memory:" in r.output


def test_console_command_non_loopback_warning(monkeypatch, tmp_path):
    import uvicorn

    monkeypatch.setenv("ATLAS_DB_URL", f"sqlite+pysqlite:///{tmp_path}/a.db")
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port: None)
    r = CliRunner().invoke(
        cli_mod.app, ["console", "--device", "S", "--host", "10.0.0.5"]
    )
    assert r.exit_code == 0
    assert "only the Host header 10.0.0.5:8766 is accepted" in r.output


# ---- task 21: max steps, generated variables ---------------------------------------------


def generate_script():
    edit = idx("conversation_empty.xml", "compose_message_text")
    send = idx("conversation_empty.xml", "send_message_button_icon")
    first = resp(
        [
            AiAction(type="type_text", element_index=edit, text_template="{pw}"),
            AiAction(type="tap", element_index=send),
        ]
    ).model_copy(update={"generated": {"pseudo": "bob_4821"}})
    return [first, resp(goal_reached=True), resp(goal_reached=True)]


def test_max_steps_is_passed_to_the_run(setup):
    t = setup(password_script())
    r = t.post("/api/start", {**START, "max_steps": 7})
    assert r.status_code == 200, r.text
    assert t.console._run._config.max_steps == 7
    assert t.console.atlas.config.max_steps == 30  # the shared config is untouched
    t.console.stop()


def test_max_steps_default_of_the_console(setup):
    t = setup(password_script())
    assert t.post("/api/start", {**START, "max_steps": None}).status_code == 200
    assert t.console._run._config.max_steps == 100
    assert t.console.atlas.config.max_steps == 30  # engine and CLI: unchanged
    t.console.stop()
    page = t.client.get("/").text
    assert 'placeholder="100"' in page and "100 par défaut" in page


@pytest.mark.parametrize("bad", [0, 501, "x"])
def test_max_steps_out_of_range_is_422(setup, bad):
    t = setup(password_script())
    assert t.post("/api/start", {**START, "max_steps": bad}).status_code == 422


def test_generated_variables_listed_and_secret_only_revealed_on_post(setup, store):
    t = setup(generate_script())
    body = {**START, "generate": "pw:password, pseudo:text:8 à 20 caractères"}
    r = t.post("/api/start", body)
    assert r.status_code == 200, r.text
    t.console.wait_idle(5)
    s = t.state()
    assert s["status"] == "done", s
    pw = t.console._run.generated["pw"].reveal()
    gen = {g["name"]: g for g in s["generated"]}
    assert gen["pseudo"] == {"name": "pseudo", "secret": False, "value": "bob_4821"}
    assert gen["pw"] == {"name": "pw", "secret": True, "value": None}
    assert ("send_keys", pw) in t.phone.calls
    everything = "\n".join(t.bodies) + db_dump(store)
    assert pw not in everything
    r = t.post("/api/reveal", {"name": "pw"})
    assert r.status_code == 200 and r.json() == {"name": "pw", "value": pw}
    assert r.headers["cache-control"] == "no-store"
    assert t.post("/api/reveal", {"name": "pseudo"}).json()["value"] == "bob_4821"
    assert t.post("/api/reveal", {"name": "nope"}).status_code == 404


def test_reveal_requires_csrf_and_origin(setup):
    t = setup(generate_script())
    t.post("/api/start", {**START, "generate": "pw:password,pseudo"})
    t.console.wait_idle(5)
    pw = t.console._run.generated["pw"].reveal()
    no_token = t.client.post(
        "/api/reveal", json={"name": "pw"}, headers={"Origin": BASE}
    )
    bad_origin = t.post("/api/reveal", {"name": "pw"}, Origin="http://evil.test")
    no_origin = t.client.post(
        "/api/reveal",
        json={"name": "pw"},
        headers={"X-CSRF-Token": "wrong", "Origin": BASE},
    )
    for r in (no_token, bad_origin, no_origin):
        assert r.status_code == 403 and pw not in r.text
    assert t.client.get("/api/reveal").status_code in (403, 405)


def test_reveal_without_run_is_404(setup):
    t = setup(password_script())
    assert t.post("/api/reveal", {"name": "pw"}).status_code == 404


def test_bad_generate_field_is_400(setup):
    t = setup(password_script())
    r = t.post("/api/start", {**START, "generate": "pw:email"})
    assert r.status_code == 400
    r = t.post("/api/start", {**START, "generate": "user"})  # a given variable
    assert r.status_code == 400


def test_page_has_generate_and_max_steps_fields(setup):
    t = setup(password_script())
    page = t.client.get("/").text
    assert 'id="generate"' in page and 'id="max-steps"' in page
    assert 'id="generated"' in page
    js = t.client.get("/static/console.js").text
    assert "/api/reveal" in js and "afficher" in js
