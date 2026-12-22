from pathlib import Path

import pytest
from typer.testing import CliRunner

from adb_atlas import Atlas, AtlasConfig, File, Outcome, RunFinishedError, Secret
from adb_atlas import cli as cli_mod
from adb_atlas.ai.schema import AiAction, NavigatorResponse
from adb_atlas.cli import app, parse_vars
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.testing import FakeNavigator

FIXTURES = Path(__file__).parent / "fixtures" / "dumps"
runner = CliRunner()


def dump(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def idx(name: str, rid: str) -> int:
    for n in iter_nodes(parse_dump(dump(name))):
        if n.resource_id.endswith(rid):
            return n.index
    raise LookupError(rid)


# ---- variable parsing ------------------------------------------------------------


def test_parse_vars(tmp_path):
    photo = tmp_path / "x.jpg"
    photo.write_bytes(b"jpg")
    v = parse_vars([f"photo=@{photo}", "msg=a=b"], ["code=1"])
    assert v["photo"] == File(path=str(photo))
    assert v["msg"] == "a=b"
    assert isinstance(v["code"], Secret) and v["code"].reveal() == "1"
    assert "1" not in repr(v["code"])


def test_missing_file_is_an_error(tmp_path):
    with pytest.raises(Exception, match="not found"):
        parse_vars([f"photo=@{tmp_path}/missing.jpg"], [])


def test_malformed_var():
    with pytest.raises(Exception, match="k=v"):
        parse_vars(["novalue"], [])


# ---- commands --------------------------------------------------------------------


class StubRun:
    def __init__(self, actions):
        self.actions = list(actions)
        self.finished = None
        self.reports = []
        self.provided = {}
        self.generated = {}

    def next_step(self, obs):
        a = self.actions.pop(0)
        if isinstance(a, BaseException):
            raise a
        return a

    def report(self, outcome):
        self.reports.append(outcome)

    def provide(self, variables):
        self.provided.update(variables)

    def finish(self, status, learn=True):
        if self.finished and self.finished != status:
            raise RunFinishedError("already finished")
        self.finished = status


class StubAtlas:
    def __init__(self, run):
        self.run = run
        self.started = None
        self.max_steps = None

    def start_run(
        self, device_id, goal, variables, entity_vars=(), resolvables=(), generate=()
    ):
        self.started = (device_id, goal, dict(variables))
        self.entity_vars = list(entity_vars)
        self.resolvables = list(resolvables)
        self.generate = list(generate)
        return self.run


class StubDriver:
    def __init__(self):
        self.executed = []
        self.actions = []

    def observe(self):
        return object()

    def execute(self, action):
        self.executed.append(action.type)
        self.actions.append(action)
        return Outcome(ok=True)


def act(t, **kw):
    from adb_atlas.contract import Action

    return Action(type=t, source=kw.pop("source", "atlas"), **kw)


@pytest.fixture
def stubs(monkeypatch):
    def install(actions):
        run = StubRun(actions)
        atlas = StubAtlas(run)
        driver = StubDriver()
        monkeypatch.setattr(
            cli_mod,
            "make_atlas",
            lambda max_steps=None: (setattr(atlas, "max_steps", max_steps), atlas)[1],
        )
        monkeypatch.setattr(cli_mod, "make_driver", lambda serial: driver)
        monkeypatch.setattr(cli_mod, "_sleep", lambda s: None)
        return atlas, run, driver

    return install


def invoke(*args):
    return runner.invoke(app, ["run", "--device", "S", "--goal", "G {m}", *args])


def test_run_passes_vars_and_launches_app(stubs, tmp_path):
    photo = tmp_path / "p.jpg"
    photo.write_bytes(b"x")
    atlas, run, driver = stubs([act("tap"), act("done")])
    r = invoke(
        "--var",
        "m=hi",
        "--var",
        f"p=@{photo}",
        "--secret",
        "c=s3cr3t",
        "--app",
        "com.x",
    )
    assert r.exit_code == 0, r.output
    dev, goal, variables = atlas.started
    assert (dev, goal) == ("S", "G {m}")
    assert variables["m"] == "hi" and variables["p"] == File(path=str(photo))
    assert isinstance(variables["c"], Secret)
    assert driver.executed == ["launch_app", "tap"]
    assert run.finished == "done" and len(run.reports) == 1
    assert "[atlas] tap" in r.output and "s3cr3t" not in r.output


def test_need_variable_aborts(stubs):
    from adb_atlas.contract import MissingVariable

    _, run, driver = stubs(
        [act("need_variable", missing=MissingVariable(name="lieu", description="où ?"))]
    )
    r = invoke()
    assert r.exit_code == 2
    assert "lieu" in r.output and run.finished == "aborted"
    assert driver.executed == []


def test_failed_exit_code(stubs):
    _, run, _ = stubs([act("failed", reason="impossible")])
    r = invoke()
    assert r.exit_code == 1 and run.finished == "failed" and "impossible" in r.output


def test_wait_sleeps_then_observes_again(stubs):
    _, _run, driver = stubs([act("wait"), act("done")])
    assert invoke().exit_code == 0
    assert driver.executed == ["wait"]


def test_ctrl_c_aborts_cleanly(stubs):
    _, run, _ = stubs([KeyboardInterrupt()])
    r = invoke()
    assert run.finished == "aborted" and r.exit_code == 130


def test_exception_fails_run_and_exits_1(stubs):
    _, run, _ = stubs([RuntimeError("boom")])
    r = invoke()
    assert r.exit_code == 1 and run.finished == "failed"  # not a user abort
    assert "error: RuntimeError" in r.output and "boom" not in r.output
    stubs([RuntimeError("boom")])
    r = invoke("--verbose")
    assert "error: RuntimeError: boom" in r.output


def test_secret_never_in_error_output(stubs):
    for flags in ([], ["--verbose"]):
        stubs([RuntimeError("bad code s3cr3t here")])
        r = invoke("--secret", "c=s3cr3t", *flags)
        assert "s3cr3t" not in r.output and r.exit_code == 1
    assert "bad code *** here" in r.output


def test_observe_exception_fails_run(stubs):
    _, run, driver = stubs([act("done")])
    driver.observe = lambda: (_ for _ in ()).throw(OSError("adb gone"))
    r = invoke()
    assert r.exit_code == 1 and run.finished == "failed"


def test_max_steps_passed(stubs):
    atlas, _, _ = stubs([act("done")])
    assert invoke("--max-steps", "7").exit_code == 0
    assert atlas.max_steps == 7


def test_double_at_is_literal():
    assert parse_vars(["msg=@@bob"], [])["msg"] == "@bob"


def test_bad_var_exits_2(stubs):
    stubs([])
    assert invoke("--var", "oops").exit_code == 2


def test_web_requires_db_url(monkeypatch):
    monkeypatch.delenv("ATLAS_DB_URL", raising=False)
    r = runner.invoke(app, ["web"])
    assert r.exit_code == 1 and "ATLAS_DB_URL" in r.output


def test_web_serves_on_loopback_by_default(monkeypatch):
    import uvicorn

    calls = []
    monkeypatch.setenv("ATLAS_DB_URL", "sqlite+pysqlite:///:memory:")
    monkeypatch.setattr(uvicorn, "run", lambda a, **kw: calls.append(kw))
    r = runner.invoke(app, ["web"])
    assert r.exit_code == 0 and calls == [{"host": "127.0.0.1", "port": 8765}]
    assert "warning" not in r.output
    r = runner.invoke(app, ["web", "--host", "0.0.0.0", "--port", "9000"])
    assert calls[-1] == {"host": "0.0.0.0", "port": 9000}
    assert "not loopback" in r.output


def test_db_upgrade(monkeypatch):
    seen = []
    monkeypatch.setattr(cli_mod, "upgrade", seen.append)
    monkeypatch.setenv("ATLAS_DB_URL", "sqlite:///x.db")
    assert runner.invoke(app, ["db", "upgrade"]).exit_code == 0
    assert seen == ["sqlite:///x.db"]
    monkeypatch.delenv("ATLAS_DB_URL")
    assert runner.invoke(app, ["db", "upgrade"]).exit_code != 0


def test_record_fixture(monkeypatch, tmp_path):
    class D:
        def observe(self):
            from adb_atlas.contract import Observation

            return Observation(
                ui_dump="<hierarchy/>",
                screenshot=b"PNG",
                package="p",
                screen_size=(1, 1),
            )

    monkeypatch.setattr(cli_mod, "make_driver", lambda serial: D())
    args = ["record-fixture", "--device", "S", "--name", "home", "--out", str(tmp_path)]
    assert runner.invoke(app, args).exit_code == 0
    assert (tmp_path / "dumps" / "home.xml").read_text() == "<hierarchy/>"
    assert (tmp_path / "screens" / "home.png").read_bytes() == b"PNG"
    r = runner.invoke(app, args)  # refuses to overwrite
    assert r.exit_code != 0 and "exists" in r.output
    assert runner.invoke(app, [*args, "--force"]).exit_code == 0
    bad = runner.invoke(
        app,
        ["record-fixture", "--device", "S", "--name", "../x", "--out", str(tmp_path)],
    )
    assert bad.exit_code != 0


# ---- full loop on SQLite with a fake device -------------------------------------


def test_full_run_ends_in_done(monkeypatch, store):
    from fake_device import FakeDevice

    from adb_atlas.drivers.adb import AdbDriver

    edit = idx("conversation_empty.xml", "compose_message_text")
    send = idx("conversation_empty.xml", "send_message_button_icon")
    nav = FakeNavigator(
        [
            NavigatorResponse(
                screen_name="Conversation",
                screen_description="d",
                is_obstacle=False,
                actions=[
                    AiAction(
                        type="type_text",
                        element_index=edit,
                        text_template="{message}",
                        field_role="corps",
                    ),
                    AiAction(type="tap", element_index=send),
                ],
                goal_reached=False,
            ),
            NavigatorResponse(
                screen_name="Conversation",
                screen_description="d",
                is_obstacle=False,
                actions=[],
                goal_reached=True,
            ),
        ]
    )
    atlas = Atlas(AtlasConfig(db_url=store.db_url), navigator=nav, store=store)

    class Phone(FakeDevice):
        stage = 0

        def dump_hierarchy(self):
            return dump(
                "conversation_filled.xml"
                if self.stage == 1
                else "conversation_empty.xml"
            )

        def app_current(self):
            return {"package": "com.google.android.apps.messaging", "activity": ".Conv"}

        def send_keys(self, text, clear=False):
            super().send_keys(text, clear)
            self.stage = 1

        def click(self, x, y):
            super().click(x, y)
            if self.stage == 1:
                self.stage = 2

    phone = Phone()
    monkeypatch.setattr(cli_mod, "make_atlas", lambda max_steps=None: atlas)
    monkeypatch.setattr(
        cli_mod,
        "make_driver",
        lambda serial: AdbDriver(serial, device=phone, sleep=lambda s: None),
    )
    monkeypatch.setattr(cli_mod, "_sleep", lambda s: None)
    r = runner.invoke(
        app,
        [
            "run",
            "--device",
            "S",
            "--goal",
            "Envoyer {message}",
            "--var",
            "message=Salut à toi",
        ],
    )
    assert r.exit_code == 0, r.output
    assert ("send_keys", "Salut à toi") in phone.calls
    assert "done" in r.output
    assert store.recent_runs()[0]["status"] == "done"  # finally did not overwrite it


# ---- navigate --------------------------------------------------------------------


class StubNavAtlas(StubAtlas):
    def __init__(self, run, home=None):
        super().__init__(run)
        self.home = home
        self.navigated = None

    def home_screen(self, package):
        return self.home

    def navigate_home(self, device_id, package, variables=None):
        self.navigated = (device_id, "home")
        self.home_package = package
        return self.run

    def navigate(self, device_id, target_screen_id, variables=None):
        if target_screen_id == 404:
            raise ValueError("unknown screen 404")
        self.navigated = (device_id, target_screen_id)
        return self.run


@pytest.fixture
def nav_stubs(monkeypatch):
    def install(actions, home=None):
        run = StubRun(actions)
        atlas = StubNavAtlas(run, home)
        driver = StubDriver()
        monkeypatch.setattr(
            cli_mod,
            "make_atlas",
            lambda max_steps=None: (setattr(atlas, "max_steps", max_steps), atlas)[1],
        )
        monkeypatch.setattr(cli_mod, "make_driver", lambda serial: driver)
        return atlas, run, driver

    return install


def nav_invoke(*args):
    return runner.invoke(app, ["navigate", "--device", "S", *args])


def test_navigate_to_screen(nav_stubs):
    atlas, run, driver = nav_stubs([act("back"), act("done")])
    r = nav_invoke("--to", "7", "--max-steps", "5")
    assert r.exit_code == 0, r.output
    assert atlas.navigated == ("S", 7) and atlas.max_steps == 5
    assert driver.executed == ["back"] and run.finished == "done"
    assert atlas.started is None  # never a goal run


def test_navigate_home_calls_navigate_home(nav_stubs):
    atlas, _run, _ = nav_stubs([act("done")])  # no known home screen needed
    assert nav_invoke("--home", "--app", "com.x").exit_code == 0
    assert atlas.navigated == ("S", "home") and atlas.home_package == "com.x"


def test_navigate_failures(nav_stubs):
    _, run, _ = nav_stubs([act("failed", reason="no known path from A to B")])
    r = nav_invoke("--to", "1")
    assert r.exit_code == 1 and run.finished == "failed" and "no known path" in r.output
    nav_stubs([])
    r = nav_invoke("--to", "404")
    assert r.exit_code == 1 and "unknown screen 404" in r.output


def test_navigate_exception_fails_and_hides_details(nav_stubs):
    _, run, _ = nav_stubs([RuntimeError("boom")])
    r = nav_invoke("--to", "1")
    assert r.exit_code == 1 and run.finished == "failed"
    assert "error: RuntimeError" in r.output and "boom" not in r.output
    nav_stubs([RuntimeError("boom")])
    assert "RuntimeError: boom" in nav_invoke("--to", "1", "--verbose").output


def test_navigate_bad_arguments(nav_stubs):
    nav_stubs([])
    assert nav_invoke().exit_code == 2
    assert nav_invoke("--to", "1", "--home", "--app", "x").exit_code == 2
    assert nav_invoke("--home").exit_code == 2
    assert nav_invoke("--to", "1", "--app", "x").exit_code == 2


def test_navigate_home_full_loop(monkeypatch, store):
    """Home = cold start: from a conversation, never the back edge; no AI."""
    from fake_device import FakeDevice

    from adb_atlas.drivers.adb import AdbDriver
    from adb_atlas.recipe import RecipeStep

    fab = idx("messages_list_3.xml", "start_chat_fab")
    learn = FakeNavigator(
        [
            NavigatorResponse(
                screen_name="Liste",
                screen_description="d",
                is_obstacle=False,
                actions=[AiAction(type="tap", element_index=fab)],
                goal_reached=False,
            ),
            NavigatorResponse(
                screen_name="Conversation",
                screen_description="d",
                is_obstacle=False,
                actions=[],
                goal_reached=True,
            ),
        ]
    )
    from adb_atlas.contract import Observation

    pkg = "com.google.android.apps.messaging"

    def ob(name):
        return Observation(
            ui_dump=dump(name), package=pkg, activity=".Conv", screen_size=(1080, 2400)
        )

    learner = Atlas(AtlasConfig(db_url=store.db_url), navigator=learn, store=store)
    r1 = learner.start_run("S", "Ouvrir une conversation", {})
    assert r1.next_step(ob("messages_list_3.xml")).type == "tap"
    r1.report(Outcome(ok=True))
    assert r1.next_step(ob("conversation_empty.xml")).type == "done"
    screens, _ = store.app_graph(pkg)
    ids = {s.name: s.id for s in screens}
    store.record_transition(
        ids["Conversation"], ids["Liste"], "other", RecipeStep(type="back")
    )

    nav = FakeNavigator([])
    atlas = Atlas(AtlasConfig(db_url=store.db_url), navigator=nav, store=store)

    class Phone(FakeDevice):
        cold = False

        def dump_hierarchy(self):
            return dump(
                "messages_list_3.xml" if self.cold else "conversation_empty.xml"
            )

        def app_current(self):
            return {"package": pkg, "activity": ".Conv"}

        def app_start(self, p, stop=False):
            super().app_start(p, stop=stop)
            self.cold = self.cold or stop

    phone = Phone()
    monkeypatch.setattr(cli_mod, "make_atlas", lambda max_steps=None: atlas)
    monkeypatch.setattr(
        cli_mod,
        "make_driver",
        lambda serial: AdbDriver(serial, device=phone, sleep=lambda s: None),
    )
    r = runner.invoke(app, ["navigate", "--device", "S", "--home", "--app", pkg])
    assert r.exit_code == 0, r.output
    assert ("app_start", pkg, "stop") in phone.calls and "done" in r.output
    assert ("press", "back") not in phone.calls
    assert nav.requests == []
    goal = f"navigate:home:{pkg}"
    assert [r["status"] for r in store.recent_runs() if r["goal"] == goal] == ["done"]


def test_run_app_launch_is_cold(stubs):
    _, _, driver = stubs([act("done")])
    r = invoke("--app", "com.x")
    assert r.exit_code == 0, r.output
    first = driver.actions[0]
    assert first.type == "launch_app" and first.package == "com.x" and first.cold


def test_describe_shows_cold_launch():
    line = cli_mod._describe(act("launch_app", package="com.x", cold=True))
    assert "launch_app com.x (cold)" in line
    assert "(cold)" not in cli_mod._describe(act("launch_app", package="com.x"))


def test_navigate_home_cold_launch_full_loop(monkeypatch, store):
    """Real resume scenario: the phone shows a conversation, no back edge known;
    the cold launch lands on the AI-flagged home list."""
    from fake_device import FakeDevice

    from adb_atlas.contract import Observation
    from adb_atlas.drivers.adb import AdbDriver

    pkg = "com.google.android.apps.messaging"

    def ob(name):
        return Observation(
            ui_dump=dump(name), package=pkg, activity=".Conv", screen_size=(1080, 2400)
        )

    home = NavigatorResponse(
        screen_name="Liste",
        screen_description="d",
        is_obstacle=False,
        is_app_home=True,
        actions=[
            AiAction(
                type="tap", element_index=idx("messages_list_3.xml", "start_chat_fab")
            )
        ],
        goal_reached=False,
    )
    conv = NavigatorResponse(
        screen_name="Conversation",
        screen_description="d",
        is_obstacle=False,
        actions=[],
        goal_reached=True,
    )
    learner = Atlas(
        AtlasConfig(db_url=store.db_url),
        navigator=FakeNavigator([home, conv]),
        store=store,
    )
    r1 = learner.start_run("S", "Ouvrir une conversation", {})
    assert r1.next_step(ob("messages_list_3.xml")).type == "tap"
    r1.report(Outcome(ok=True))
    assert r1.next_step(ob("conversation_empty.xml")).type == "done"

    class Phone(FakeDevice):
        cold = False

        def dump_hierarchy(self):
            return dump(
                "messages_list_3.xml" if self.cold else "conversation_empty.xml"
            )

        def app_current(self):
            return {"package": pkg, "activity": ".Conv"}

        def app_start(self, p, stop=False):
            super().app_start(p, stop=stop)
            self.cold = self.cold or stop

    phone = Phone()
    nav = FakeNavigator([])
    atlas = Atlas(AtlasConfig(db_url=store.db_url), navigator=nav, store=store)
    monkeypatch.setattr(cli_mod, "make_atlas", lambda max_steps=None: atlas)
    monkeypatch.setattr(
        cli_mod,
        "make_driver",
        lambda serial: AdbDriver(serial, device=phone, sleep=lambda s: None),
    )
    r = runner.invoke(app, ["navigate", "--device", "S", "--home", "--app", pkg])
    assert r.exit_code == 0, r.output
    assert ("app_start", pkg, "stop") in phone.calls
    assert f"launch_app {pkg} (cold)" in r.output and "done" in r.output
    assert nav.requests == []


def test_screens_command_lists_and_sets_home(monkeypatch, store):
    from adb_atlas.screen.fingerprint import Fingerprint

    kw = {
        "description": "",
        "thumbnail": None,
        "elements": [],
        "locale": None,
        "app_version": None,
    }
    a = store.upsert_screen(
        Fingerprint("k-a", frozenset({"a"}), False),
        "com.x",
        None,
        name="Liste",
        is_obstacle=False,
        **kw,
    ).id
    b = store.upsert_screen(
        Fingerprint("k-b", frozenset({"b"}), False),
        "com.x",
        None,
        name="Popup",
        is_obstacle=True,
        **kw,
    ).id
    other = store.upsert_screen(
        Fingerprint("k-c", frozenset({"c"}), False),
        "com.y",
        None,
        name="Ailleurs",
        is_obstacle=False,
        **kw,
    ).id
    atlas = Atlas(AtlasConfig(db_url=store.db_url), store=store)
    monkeypatch.setattr(cli_mod, "make_atlas", lambda max_steps=None: atlas)

    r = runner.invoke(app, ["screens", "--app", "com.x"])
    assert r.exit_code == 0, r.output
    assert f"{a}\tListe" in r.output and f"{b}\tPopup" in r.output
    assert (
        "obstacle" in r.output and "🏠" not in r.output and "Ailleurs" not in r.output
    )

    r = runner.invoke(app, ["screens", "--app", "com.x", "--set-home", str(a)])
    assert r.exit_code == 0, r.output
    assert store.get_screen(a).is_home is True and "🏠" in r.output
    r = runner.invoke(app, ["screens", "--app", "com.x", "--unset-home", str(a)])
    assert r.exit_code == 0 and store.get_screen(a).is_home is False

    # never another app's screen, never an unknown id
    r = runner.invoke(app, ["screens", "--app", "com.x", "--set-home", str(other)])
    assert r.exit_code == 1 and store.get_screen(other).is_home is False
    r = runner.invoke(app, ["screens", "--app", "com.x", "--set-home", "999"])
    assert r.exit_code == 1
    r = runner.invoke(app, ["screens", "--app", "com.none"])
    assert r.exit_code == 1 and "no known screen" in r.output


# ---- §5.10: device profile -------------------------------------------------------


class InfoDriver(StubDriver):
    def __init__(self):
        super().__init__()
        self.info_calls = 0

    def observe(self):
        from adb_atlas.contract import Observation

        return Observation(ui_dump="<x/>", package="p", screen_size=(1, 2))

    def device_info(self):
        from adb_atlas.contract import DeviceInfo

        self.info_calls += 1
        return DeviceInfo(model="Redmi")


def test_drive_sends_device_info_on_first_observation_only(stubs, monkeypatch):
    _, run, _ = stubs([act("tap"), act("tap"), act("done")])
    seen = []
    original = run.next_step
    run.next_step = lambda obs: (seen.append(obs), original(obs))[1]
    driver = InfoDriver()
    monkeypatch.setattr(cli_mod, "make_driver", lambda serial: driver)
    assert invoke().exit_code == 0
    assert driver.info_calls == 1
    assert seen[0].device_info.model == "Redmi"
    assert all(o.device_info is None for o in seen[1:])


def test_drive_survives_device_info_errors(stubs, monkeypatch):
    _, run, _ = stubs([act("done")])
    driver = InfoDriver()
    driver.device_info = lambda: (_ for _ in ()).throw(OSError("adb gone"))
    monkeypatch.setattr(cli_mod, "make_driver", lambda serial: driver)
    assert invoke().exit_code == 0 and run.finished == "done"


def test_query_action_is_described(stubs):
    _, _, driver = stubs(
        [act("query", query="installed_apps", source="ai"), act("done")]
    )
    r = invoke()
    assert r.exit_code == 0 and "[ai] query installed_apps" in r.output
    assert driver.executed == ["query"]


def test_devices_lists_stored_devices(monkeypatch, store):
    from adb_atlas.contract import AppInfo, DeviceInfo

    store.upsert_device(
        "SER1",
        DeviceInfo(
            model="Redmi 9A",
            android_version="10",
            apps=[AppInfo(package="com.a"), AppInfo(package="com.b")],
        ),
    )
    store.upsert_device("SER2", DeviceInfo())
    atlas = Atlas(AtlasConfig(db_url=store.db_url), store=store)
    monkeypatch.setattr(cli_mod, "make_atlas", lambda max_steps=None: atlas)
    r = runner.invoke(app, ["devices"])
    assert r.exit_code == 0, r.output
    lines = r.output.splitlines()
    ser1 = next(line for line in lines if line.startswith("SER1"))
    assert "Redmi 9A" in ser1 and "10" in ser1 and "2 apps" in ser1
    ser2 = next(line for line in lines if line.startswith("SER2"))
    assert "? apps" in ser2


def test_devices_empty(monkeypatch, store):
    atlas = Atlas(AtlasConfig(db_url=store.db_url), store=store)
    monkeypatch.setattr(cli_mod, "make_atlas", lambda max_steps=None: atlas)
    r = runner.invoke(app, ["devices"])
    assert r.exit_code == 0 and "no device" in r.output


def test_verbose_prints_one_line_per_ai_call(monkeypatch, store):
    from adb_atlas.ai.schema import NavigatorError

    def boom(req):
        raise NavigatorError("quota s3cr3t")

    atlas = Atlas(
        AtlasConfig(db_url=store.db_url), navigator=FakeNavigator(boom), store=store
    )
    driver = StubDriver()
    driver.observe = lambda: cli_mod.Observation(
        ui_dump=dump("messages_list_3.xml"),
        package="com.google.android.apps.messaging",
        screen_size=(1080, 2400),
    )
    monkeypatch.setattr(cli_mod, "make_atlas", lambda max_steps=None: atlas)
    monkeypatch.setattr(cli_mod, "make_driver", lambda serial: driver)
    r = invoke("--secret", "c=s3cr3t", "--verbose")
    assert r.exit_code == 1
    line = next(x for x in r.output.splitlines() if x.startswith("[ai call]"))
    assert "error" in line and "ms" in line
    assert "s3cr3t" not in r.output
    r = invoke("--secret", "c=s3cr3t")  # not verbose: no AI line
    assert "[ai call]" not in r.output


def test_run_passes_entity_vars(stubs):
    atlas, _, _ = stubs([act("done")])
    r = invoke("--var", "m=hi", "--var", "c=Paul", "--entity", "c")
    assert r.exit_code == 0, r.output
    assert atlas.entity_vars == ["c"]


# ---- task 17: --ask / --resolvable ---------------------------------------------------


def _need(**kw):
    from adb_atlas.contract import MissingVariable

    return act("need_variable", missing=MissingVariable(**kw))


def test_ask_prompts_and_provides_text(stubs):
    _, run, driver = stubs([_need(name="lieu", description="où ?"), act("done")])
    r = runner.invoke(
        app, ["run", "--device", "S", "--goal", "G", "--ask"], input="Paris\n"
    )
    assert r.exit_code == 0, r.output
    assert run.provided == {"lieu": "Paris"} and run.finished == "done"
    assert "où ?" in r.output
    assert driver.executed == []  # need_variable is never executed


def test_ask_hides_secret_and_never_echoes_it(stubs):
    code = "482913"
    _, run, _ = stubs(
        [
            _need(name="otp_email", description="code du mail", kind="otp_email"),
            act("type_text", text=code),
            act("done"),
        ]
    )
    r = runner.invoke(
        app,
        ["run", "--device", "S", "--goal", "G", "--ask", "--verbose"],
        input=code + "\n",
    )
    assert r.exit_code == 0, r.output
    value = run.provided["otp_email"]
    assert isinstance(value, Secret) and value.reveal() == code
    assert code not in r.output


def test_ask_choice_shows_numbered_options(stubs):
    _, run, _ = stubs(
        [
            _need(
                name="compte",
                description="quel compte ?",
                kind="choice",
                options=["Perso", "Pro"],
            ),
            act("done"),
        ]
    )
    r = runner.invoke(
        app, ["run", "--device", "S", "--goal", "G", "--ask"], input="2\n"
    )
    assert r.exit_code == 0, r.output
    assert "1) Perso" in r.output and "2) Pro" in r.output
    assert run.provided == {"compte": "Pro"}


def test_ask_file_kind_gives_a_file(stubs, tmp_path):
    photo = tmp_path / "p.jpg"
    photo.write_bytes(b"x")
    _, run, _ = stubs(
        [_need(name="photo", description="photo", kind="file"), act("done")]
    )
    r = runner.invoke(
        app, ["run", "--device", "S", "--goal", "G", "--ask"], input=f"{photo}\n"
    )
    assert r.exit_code == 0, r.output
    assert run.provided == {"photo": File(path=str(photo))}


def test_ask_without_input_aborts_with_2(stubs):
    _, run, _ = stubs([_need(name="lieu", description="où ?")])
    r = runner.invoke(app, ["run", "--device", "S", "--goal", "G", "--ask"], input="")
    assert r.exit_code == 2 and run.finished == "aborted"


def test_resolvable_option_parsed(stubs):
    from adb_atlas.contract import ResolvableSpec

    atlas, _, _ = stubs([act("done")])
    r = invoke(
        "--resolvable",
        "otp_email:otp_email:code reçu: par mail",
        "--resolvable",
        "pwd:password",
    )
    assert r.exit_code == 0, r.output
    assert atlas.resolvables == [
        ResolvableSpec(
            name="otp_email", kind="otp_email", description="code reçu: par mail"
        ),
        ResolvableSpec(name="pwd", kind="password"),
    ]


@pytest.mark.parametrize("raw", ["justname", "x:pigeon", ":text"])
def test_bad_resolvable_exits_2(stubs, raw):
    stubs([act("done")])
    r = invoke("--resolvable", raw)
    assert r.exit_code == 2


def test_ask_secret_choice_maps_then_wraps(stubs):
    _, run, _ = stubs(
        [
            _need(
                name="c",
                description="choix",
                kind="choice",
                secret=True,
                options=["Perso", "Pro"],
            ),
            act("done"),
        ]
    )
    r = runner.invoke(
        app, ["run", "--device", "S", "--goal", "G", "--ask"], input="2\n"
    )
    assert r.exit_code == 0, r.output
    value = run.provided["c"]
    assert isinstance(value, Secret) and value.reveal() == "Pro"


def test_ask_choice_unicode_digit_does_not_crash(stubs):
    _, run, _ = stubs(
        [
            _need(name="c", description="choix", kind="choice", options=["A"]),
            act("done"),
        ]
    )
    r = runner.invoke(
        app, ["run", "--device", "S", "--goal", "G", "--ask"], input="²\n"
    )
    assert r.exit_code == 0, r.output
    assert run.provided == {"c": "²"}


def test_ask_text_need_of_password_resolvable_is_hidden(stubs):
    pw = "hunter2secret"
    _, run, _ = stubs([_need(name="pwd", description="mdp"), act("done")])
    r = runner.invoke(
        app,
        [
            "run",
            "--device",
            "S",
            "--goal",
            "G",
            "--ask",
            "--resolvable",
            "pwd:password",
        ],
        input=pw + "\n",
    )
    assert r.exit_code == 0, r.output
    assert isinstance(run.provided["pwd"], Secret) and pw not in r.output


def test_ask_strips_control_chars_from_echo(stubs):
    from adb_atlas.contract import Action, MissingVariable

    missing = MissingVariable.model_construct(
        name="c",
        description="x\x1b]0;pwn\x07y",
        kind="choice",
        secret=False,
        options=["A\x1b[2J"],
    )
    _, _run, _ = stubs(
        [
            Action(type="need_variable", source="atlas").model_copy(
                update={"missing": missing}
            ),
            act("done"),
        ]
    )
    r = runner.invoke(
        app, ["run", "--device", "S", "--goal", "G", "--ask"], input="1\n"
    )
    assert r.exit_code == 0, r.output
    assert "\x1b" not in r.output and "\x07" not in r.output


def test_full_run_password_resolvable_with_ai_text_kind(monkeypatch, store):
    """Reviewer probe: --resolvable pwd:password while the AI says kind=text.
    The password (also shown on screen) never reaches the output nor the DB."""
    from fake_device import FakeDevice
    from sqlalchemy import text

    from adb_atlas.contract import MissingVariable
    from adb_atlas.drivers.adb import AdbDriver

    pw = "hunter2secret"
    edit = idx("conversation_empty.xml", "compose_message_text")
    send = idx("conversation_empty.xml", "send_message_button_icon")

    def r(actions=None, goal_reached=False):
        return NavigatorResponse(
            screen_name="Login",
            screen_description="d",
            is_obstacle=False,
            actions=actions or [],
            goal_reached=goal_reached,
        )

    nav = FakeNavigator(
        [
            r(
                [
                    AiAction(
                        type="need_variable",
                        missing=MissingVariable(
                            name="pwd", description="mot de passe", kind="text"
                        ),
                    )
                ]
            ),
            r(
                [
                    AiAction(
                        type="type_text", element_index=edit, text_template="{pwd}"
                    ),
                    AiAction(type="tap", element_index=send),
                ]
            ),
            r(goal_reached=True),
            r(goal_reached=True),
        ]
    )
    atlas = Atlas(AtlasConfig(db_url=store.db_url), navigator=nav, store=store)
    filled = dump("conversation_filled.xml").replace(
        'text="Bonjour Paul"', f'text="{pw}"'
    )

    class Phone(FakeDevice):
        stage = 0

        def dump_hierarchy(self):
            return filled if self.stage == 1 else dump("conversation_empty.xml")

        def app_current(self):
            return {"package": "com.google.android.apps.messaging", "activity": ".C"}

        def send_keys(self, text, clear=False):
            super().send_keys(text, clear)
            self.stage = 1

        def click(self, x, y):
            super().click(x, y)
            if self.stage == 1:
                self.stage = 2

    phone = Phone()
    monkeypatch.setattr(cli_mod, "make_atlas", lambda max_steps=None: atlas)
    monkeypatch.setattr(
        cli_mod,
        "make_driver",
        lambda serial: AdbDriver(serial, device=phone, sleep=lambda s: None),
    )
    monkeypatch.setattr(cli_mod, "_sleep", lambda s: None)
    res = runner.invoke(
        app,
        ["run", "--device", "S", "--goal", "Se connecter", "--ask", "--verbose"]
        + ["--resolvable", "pwd:password"],
        input=pw + "\n",
    )
    assert res.exit_code == 0, res.output
    assert ("send_keys", pw) in phone.calls
    assert pw not in res.output
    rows = []
    with store.engine.connect() as conn:
        names = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table'")
        ).scalars()
        for name in list(names):
            rows += [repr(row) for row in conn.execute(text(f'SELECT * FROM "{name}"'))]
    assert pw not in "\n".join(rows)


# ---- task 21: generated variables ------------------------------------------------------


def test_parse_generate():
    from adb_atlas.cli import parse_generate

    specs = parse_generate(["username", "pw:password", "pseudo:text:8-20, a:b"])
    assert [(g.name, g.kind, g.hint) for g in specs] == [
        ("username", "text", ""),
        ("pw", "password", ""),
        ("pseudo", "text", "8-20, a:b"),
    ]


def test_bad_generate_exits_2(stubs):
    stubs([act("done")])
    assert invoke("--generate", "pw:email").exit_code == 2
    assert invoke("--generate", "bad name").exit_code == 2


def test_generate_passed_and_values_printed_secrets_masked(stubs):
    atlas, run, _ = stubs([act("done")])
    run.generated = {"username": "bob_42", "pw": Secret("Zx9!secretpw-_aa")}
    r = invoke("--generate", "username", "--generate", "pw:password")
    assert r.exit_code == 0, r.output
    assert [g.name for g in atlas.generate] == ["username", "pw"]
    assert atlas.generate[1].kind == "password"
    assert "username = bob_42" in r.output
    assert "pw = ***" in r.output and "Zx9!secretpw-_aa" not in r.output
    assert "--reveal-generated" in r.output


def test_reveal_generated_prints_secrets(stubs):
    _, run, _ = stubs([act("failed", reason="x")])
    run.generated = {"pw": Secret("Zx9!secretpw-_aa")}
    r = invoke("--generate", "pw:password", "--reveal-generated")
    assert r.exit_code == 1  # printed even when the run failed
    assert "pw = Zx9!secretpw-_aa" in r.output


def test_generated_secret_masked_in_driven_lines(stubs):
    # an action line naming a generated secret is masked like a given secret
    _, run, _ = stubs([act("tap", reason="typed Zx9secretpw"), act("done")])
    run.generated = {"pw": Secret("Zx9secretpw")}
    r = invoke("--generate", "pw:password")
    assert r.exit_code == 0, r.output
    assert "[atlas] tap" in r.output and "Zx9secretpw" not in r.output


def test_retired_generated_secret_masked_in_driven_lines(stubs):
    _, run, _ = stubs([act("tap", reason="old OldPw1!x and NewPw2!y"), act("done")])
    run.generated = {"pw": Secret("NewPw2!y")}
    run.generated_history = {"pw": [Secret("OldPw1!x"), Secret("NewPw2!y")]}
    run.retired_secrets = (Secret("OldPw1!x"),)
    r = invoke("--generate", "pw:password")
    assert r.exit_code == 0, r.output
    assert "OldPw1!x" not in r.output and "NewPw2!y" not in r.output


def test_parse_generate_length_syntax():
    from adb_atlas.cli import parse_generate
    from adb_atlas.generate import generated_length

    (spec,) = parse_generate(["pw:password:12"])
    assert generated_length(spec) == 12
