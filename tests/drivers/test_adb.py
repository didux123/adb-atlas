import pytest
from fake_device import SIZE, FakeDevice, read_fixture

from adb_atlas.contract import Action, Selector, Target
from adb_atlas.drivers.adb import AdbDriver


@pytest.fixture
def fake_device():
    return FakeDevice()


def driver(dev, **kw):
    return AdbDriver(
        "s", device=dev, sleep=lambda s: dev.calls.append(("sleep", s)), **kw
    )


T_EDIT = Target(bounds=(100, 200, 300, 400))


def test_type_text_uses_ime_for_unicode(fake_device):
    out = driver(fake_device).execute(
        Action(type="type_text", text="à bientôt é", target=T_EDIT, source="atlas")
    )
    assert out.ok
    assert ("click", 200, 300) in fake_device.calls  # focus first
    assert ("send_keys", "à bientôt é") in fake_device.calls
    assert not any(
        c[0] == "shell" and "input text" in str(c) for c in fake_device.calls
    )


def test_tap_uses_bounds_centre(fake_device):
    driver(fake_device).execute(Action(type="tap", target=T_EDIT, source="atlas"))
    assert ("click", 200, 300) in fake_device.calls
    assert ("dump_hierarchy",) not in fake_device.calls


def test_tap_falls_back_to_selector_then_rel_point(fake_device):
    sel = Selector(
        resource_id="com.google.android.apps.messaging:id/send_message_button_icon"
    )
    fake_device.dumps = [read_fixture("conversation_empty.xml")]
    driver(fake_device).execute(
        Action(type="tap", target=Target(selector=sel), source="atlas")
    )
    clicks = [c for c in fake_device.calls if c[0] == "click"]
    assert len(clicks) == 1 and clicks[0][1] > 0
    fake_device.calls.clear()
    driver(fake_device).execute(
        Action(
            type="tap",
            target=Target(
                selector=Selector(resource_id="nope:id/x"), rel_point=(0.5, 0.25)
            ),
            source="atlas",
        )
    )
    assert ("click", 540, 600) in fake_device.calls


def test_tap_without_any_location_fails(fake_device):
    out = driver(fake_device).execute(Action(type="tap", source="atlas"))
    assert not out.ok and out.error


def test_long_press(fake_device):
    driver(fake_device).execute(
        Action(type="long_press", target=T_EDIT, source="atlas")
    )
    assert ("long_click", 200, 300) in fake_device.calls


@pytest.mark.parametrize(
    "direction,expected",
    [
        ("up", ("swipe", 540, 1680, 540, 720)),
        ("down", ("swipe", 540, 720, 540, 1680)),
        ("left", ("swipe", 864, 1200, 216, 1200)),
        ("right", ("swipe", 216, 1200, 864, 1200)),
    ],
)
def test_swipe_directions(fake_device, direction, expected):
    driver(fake_device).execute(
        Action(type="swipe", direction=direction, source="atlas")
    )
    assert expected in fake_device.calls


def test_simple_actions(fake_device):
    d = driver(fake_device)
    d.execute(Action(type="back", source="atlas"))
    d.execute(Action(type="home", source="atlas"))
    d.execute(Action(type="launch_app", package="com.x", source="atlas"))
    d.execute(Action(type="wait", source="atlas"))
    assert ("press", "back") in fake_device.calls
    assert ("press", "home") in fake_device.calls
    assert ("app_start", "com.x") in fake_device.calls
    assert ("sleep", 1.0) in fake_device.calls


def test_push_file_pushes_and_scans(fake_device):
    out = driver(fake_device).execute(
        Action(
            type="push_file", file_var="photo", file_path="/tmp/a/x.jpg", source="atlas"
        )
    )
    assert out.ok
    assert fake_device.calls[0] == (
        "push",
        "/tmp/a/x.jpg",
        "/sdcard/Pictures/AdbAtlas/x.jpg",
    )
    scan = fake_device.calls[1]
    assert scan[0] == "shell" and "MEDIA_SCANNER_SCAN_FILE" in str(scan)
    assert "file:///sdcard/Pictures/AdbAtlas/x.jpg" in str(scan)


@pytest.mark.parametrize("t", ["need_variable", "done", "failed"])
def test_non_executable_actions(fake_device, t):
    out = driver(fake_device).execute(Action(type=t, source="atlas"))
    assert not out.ok and out.error


def test_exception_becomes_failed_outcome(fake_device):
    fake_device.fail_on = "click"
    out = driver(fake_device).execute(Action(type="tap", target=T_EDIT, source="atlas"))
    assert not out.ok and "click exploded" in out.error


def test_observe_waits_until_stable():
    a = read_fixture("conversation_empty.xml")
    dev = FakeDevice(dumps=[read_fixture("loading.xml"), a, a])
    obs = driver(dev).observe()
    assert obs.ui_dump == a
    assert sum(c == ("dump_hierarchy",) for c in dev.calls) == 4  # 1 after the shot


def test_observe_invalid_dump_is_not_stable_and_noise_tolerated():
    a = read_fixture("conversation_empty.xml")
    noisy = "java.lang.Exception: stack\n" + a
    dev = FakeDevice(dumps=["", noisy, noisy])
    obs = driver(dev).observe()
    assert obs.ui_dump == noisy


def test_observe_timeout_returns_last_dump():
    xs = [
        read_fixture("conversation_empty.xml"),
        read_fixture("conversation_filled.xml"),
    ]
    dev = FakeDevice(dumps=xs * 50)  # alternates: never stable
    ticks = iter(range(1000))
    d = AdbDriver(
        "s", device=dev, sleep=lambda s: None, clock=lambda: float(next(ticks))
    )
    obs = d.observe(settle_timeout=3)
    # clock: deadline = 0 + 3; reads 1, 2, 3 -> stops at the third dump, then one
    # after the screenshot: another screen, so screenshot again (task 23)
    assert sum(c == ("dump_hierarchy",) for c in dev.calls) == 4
    assert obs.ui_dump == xs[1]  # the last dump served
    assert sum(c[0] == "screenshot" for c in dev.calls) == 2


def test_observe_fills_fields():
    dev = FakeDevice(
        shell_out={
            "persist.sys.locale": "fr-FR\n",
            "dumpsys package": "    versionCode=1\n    versionName=9.8.7\n",
        }
    )
    obs = driver(dev).observe()
    assert obs.package == "com.example.app" and obs.activity == ".Main"
    assert obs.screen_size == SIZE and obs.locale == "fr-FR"
    assert obs.app_version == "9.8.7" and obs.screenshot


def test_observe_locale_fallback():
    dev = FakeDevice(shell_out={"ro.product.locale": "en-US"})
    assert driver(dev).observe().locale == "en-US"


def test_type_text_failure_never_echoes_text(fake_device):
    fake_device.fail_on = "send_keys"
    out = driver(fake_device).execute(
        Action(type="type_text", text="s3cr3t", target=T_EDIT, source="atlas")
    )
    assert out.error == "type_text failed: RuntimeError"
    assert "s3cr3t" not in out.error and "exploded" not in out.error


@pytest.mark.parametrize("helper_works", [True, False])
def test_typing_falls_back_on_the_helper_keyboard(fake_device, helper_works):
    """Seen on Android 16, helper keyboard not installed yet."""
    ready = []

    class RPCUnknownError(Exception):
        pass

    def send_keys(text, clear=False):
        if not (ready and helper_works):
            raise RPCUnknownError("NoSuchMethodException InputManager s3cr3t")
        fake_device.calls.append(("send_keys", text))

    fake_device.send_keys = send_keys
    fake_device.set_input_ime = ready.append
    out = driver(fake_device).execute(
        Action(type="type_text", text="s3cr3t", target=T_EDIT, source="atlas")
    )
    assert ready == [True] and out.ok is helper_works
    if helper_works:
        assert ("send_keys", "s3cr3t") in fake_device.calls
    else:
        assert out.error == "type_text failed: RPCUnknownError"


def test_app_version_cached_per_package():
    dev = FakeDevice(shell_out={"dumpsys package": "versionName=1.2\n"})
    d = driver(dev)
    assert d.observe().app_version == "1.2"
    assert d.observe().app_version == "1.2"
    assert sum(c[0] == "shell" and "dumpsys" in str(c) for c in dev.calls) == 1


def test_screenshot_normalised_to_png():
    import io

    from PIL import Image

    dev = FakeDevice()
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, format="JPEG")
    dev.screenshot = lambda format=None: buf.getvalue()
    shot = driver(dev).observe().screenshot
    assert shot.startswith(b"\x89PNG")


def test_swipe_default_duration(fake_device):
    calls = []
    fake_device.swipe = lambda *a: calls.append(a)
    driver(fake_device).execute(Action(type="swipe", direction="up", source="atlas"))
    assert calls[0][4] == 0.3


# ---- §5.10: device profile and queries -------------------------------------------

LAUNCHER = "query-activities"
MIUI_NOISE = (
    "WARNING: linker: /system/bin/cmd: unused DT entry: type 0x6ffffffe\n"
    "  priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=true\n"
)
PROPS = {
    "ro.product.model": "Redmi 9A",
    "ro.product.manufacturer": "Xiaomi",
    "ro.build.version.release": "10",
    "persist.sys.locale": "fr-FR",
}


def device_with(apps_out=None, pm_out=None):
    out = dict(PROPS)
    if apps_out is not None:
        out[LAUNCHER] = apps_out
    if pm_out is not None:
        out["pm list packages"] = pm_out
    return FakeDevice(shell_out=out)


def test_device_info_parses_launchable_apps_with_miui_noise():
    dev = device_with(
        MIUI_NOISE
        + "com.whatsapp/.Main\n"
        + "  com.android.settings/.Settings\n"
        + "com.whatsapp/.Other\n"
        + "com.google.android.apps.messaging/com.google.android.apps.messaging"
        ".ui.ConversationListActivity\n" + "Error: something odd\n"
    )
    d = driver(dev)
    d._versions["com.whatsapp"] = "2.24"  # cached by an earlier observation
    info = d.device_info()
    assert info.model == "Redmi 9A" and info.manufacturer == "Xiaomi"
    assert info.android_version == "10" and info.locale == "fr-FR"
    assert info.screen_size == SIZE
    assert [(a.package, a.version) for a in info.apps] == [
        ("com.android.settings", None),
        ("com.google.android.apps.messaging", None),
        ("com.whatsapp", "2.24"),
    ]
    assert not any("dumpsys" in str(c) for c in dev.calls)  # no N dumpsys calls


def test_device_info_falls_back_to_pm_list_packages():
    dev = device_with("", "package:com.b\nWARNING: linker noise\npackage:com.a\n")
    assert [a.package for a in driver(dev).device_info().apps] == ["com.a", "com.b"]


def test_device_info_apps_unknown_when_nothing_lists():
    assert driver(device_with()).device_info().apps is None


def test_execute_query_installed_apps():
    dev = device_with("com.a/.Main\n")
    out = driver(dev).execute(Action(type="query", query="installed_apps", source="ai"))
    assert out.ok and out.data == {"apps": [{"package": "com.a", "version": None}]}


def test_execute_query_installed_apps_unknown_fails():
    out = driver(device_with()).execute(
        Action(type="query", query="installed_apps", source="ai")
    )
    assert not out.ok and out.error


def test_execute_query_current_app_and_device_info():
    dev = device_with("com.a/.Main\n")
    cur = driver(dev).execute(Action(type="query", query="current_app", source="ai"))
    assert cur.ok and cur.data == {"package": "com.example.app", "activity": ".Main"}
    info = driver(dev).execute(Action(type="query", query="device_info", source="ai"))
    assert info.ok and info.data["model"] == "Redmi 9A"
    assert info.data["apps"] == [{"package": "com.a", "version": None}]


def test_execute_query_without_kind_fails(fake_device):
    out = driver(fake_device).execute(Action(type="query", source="ai"))
    assert not out.ok


def test_pm_fallback_lists_third_party_apps_first():
    out = dict(PROPS)
    out["pm list packages -3"] = "package:com.user\n"
    out["pm list packages"] = (
        "package:android\npackage:com.user\npackage:com.android.x\n"
    )
    info = driver(FakeDevice(shell_out=out)).device_info()
    assert [(a.package, a.system) for a in info.apps] == [
        ("com.user", False),
        ("android", True),
        ("com.android.x", True),
    ]


def test_screenshot_pil_image_encoded_to_png():
    from PIL import Image

    dev = FakeDevice()
    dev.screenshot = lambda format=None: Image.new("RGB", (4, 4), "red")
    shot = driver(dev).observe().screenshot
    assert shot.startswith(b"\x89PNG")


def test_inject_events_refusal_is_explained(fake_device):
    def refuse(x, y):
        raise RuntimeError(
            "java.lang.SecurityException: Injecting to another application "
            "requires INJECT_EVENTS permission"
        )

    fake_device.click = refuse
    out = driver(fake_device).execute(Action(type="tap", target=T_EDIT, source="atlas"))
    assert not out.ok
    assert out.error == (
        "input injection refused by the phone "
        "(MIUI: enable 'USB debugging (Security settings)')"
    )


def test_inject_events_refusal_explained_for_type_text(fake_device):
    def refuse(*a, **kw):
        raise RuntimeError(
            "java.lang.SecurityException: Injecting to another application "
            "requires INJECT_EVENTS permission"
        )

    fake_device.send_keys = refuse
    out = driver(fake_device).execute(
        Action(type="type_text", text="s3cr3t", target=T_EDIT, source="atlas")
    )
    assert not out.ok and "USB debugging (Security settings)" in out.error
    assert "s3cr3t" not in out.error


# ---- task 18: cold launch --------------------------------------------------------


def test_cold_launch_stops_then_starts(fake_device):
    out = driver(fake_device).execute(
        Action(type="launch_app", package="com.x", cold=True, source="atlas")
    )
    assert out.ok
    assert ("app_start", "com.x", "stop") in fake_device.calls
    assert ("app_start", "com.x") not in fake_device.calls


def test_cold_launch_falls_back_to_force_stop(fake_device):
    fake_device.fail_on = "app_start_stop"
    out = driver(fake_device).execute(
        Action(type="launch_app", package="com.x", cold=True, source="atlas")
    )
    assert out.ok
    starts = [c for c in fake_device.calls if c[0] in ("shell", "app_start")]
    assert starts == [
        ("shell", ["am", "force-stop", "com.x"]),
        ("app_start", "com.x"),
    ]


def test_warm_launch_never_stops(fake_device):
    driver(fake_device).execute(
        Action(type="launch_app", package="com.x", source="atlas")
    )
    assert ("app_start", "com.x") in fake_device.calls
    assert not any(c[0] == "shell" and "force-stop" in c[1] for c in fake_device.calls)


def test_swipe_inside_target_bounds(fake_device):
    a = Action(
        type="swipe",
        direction="up",
        target=Target(bounds=(480, 1015, 640, 1281)),
        source="ai",
    )
    driver(fake_device).execute(a)
    call = next(c for c in fake_device.calls if c[0] == "swipe")
    x1, y1, x2, y2 = call[1:5]
    assert x1 == x2 == 560
    assert 1015 < y2 < y1 < 1281  # finger moves up, inside the picker column


# ---- after a swipe, the texts settle too (task 22, fix round 1) ---------------------


def _rolling(values):
    a = read_fixture("conversation_empty.xml")
    head, tail = a.rsplit("</hierarchy>", 1)
    return [
        f'{head}<node class="android.widget.TextView" text="{v}" '
        f'bounds="[0,0][10,10]" /></hierarchy>{tail}'
        for v in values
    ]


def _clocked(dev):
    now = [0.0]

    def sleep(s):
        now[0] += s

    return AdbDriver("s", device=dev, sleep=sleep, clock=lambda: now[0]), now


def _swipe():
    return Action(type="swipe", direction="up", source="atlas")


def test_observe_after_a_swipe_waits_for_the_texts():
    dumps = _rolling([2008, 2007, 2006, 2005, 2005])
    drv, _ = _clocked(FakeDevice(dumps=dumps))
    drv.execute(_swipe())
    assert drv.observe().ui_dump == dumps[-1]


def test_observe_after_a_swipe_on_a_live_feed_is_capped():
    drv, now = _clocked(FakeDevice(dumps=_rolling(range(100))))
    drv.execute(_swipe())
    drv.observe()
    assert 1.2 <= now[0] <= 1.8


def test_texts_are_not_waited_for_without_a_swipe():
    dev = FakeDevice(dumps=_rolling(range(100)))
    drv, now = _clocked(dev)
    drv.observe()
    assert now[0] == 0.3  # structure stable at once
    drv.execute(_swipe())
    drv.observe()
    before = now[0]
    drv.observe()  # only the observation right after the swipe
    assert round(now[0] - before, 3) == 0.3


def test_slow_dumps_still_compare_the_texts_once():
    dumps = _rolling([2008, 2006, 2006])

    class Slow(FakeDevice):
        def dump_hierarchy(self):
            now[0] += 6.0  # slower than both the text cap and the settle timeout
            return super().dump_hierarchy()

    drv, now = _clocked(Slow(dumps=dumps))
    drv.execute(_swipe())
    assert drv.observe().ui_dump == dumps[1]


def test_text_cap_starts_after_the_first_dump():
    dumps = _rolling([2008, 2007, 2006, 2006])

    class Slow(FakeDevice):
        def dump_hierarchy(self):
            now[0] += 0.4
            return super().dump_hierarchy()

    drv, now = _clocked(Slow(dumps=dumps))
    now[0] = 0.0
    drv.execute(_swipe())
    assert drv.observe().ui_dump == dumps[-1]


# ---- a screen read too early (task 23, A2) ----------------------------------------------

APP = "com.example.app"


def _screen(*texts, package=APP, clickable=False):
    """Nested containers holding one text view per text (none: a bare skeleton)."""
    leaves = "".join(
        f'<node class="android.widget.TextView" package="{package}" text="{t}" '
        f'clickable="{str(clickable).lower()}" bounds="[0,{i * 9}][9,{i * 9 + 9}]" />'
        for i, t in enumerate(texts)
    )
    pager = (
        f'<node class="androidx.viewpager.widget.ViewPager" package="{package}" '
        f'scrollable="true" bounds="[0,0][1080,2400]">{leaves}</node>'
    )
    return (
        f'<hierarchy><node class="android.widget.FrameLayout" package="{package}" '
        f'bounds="[0,0][1080,2400]">{pager}</node></hierarchy>'
    )


class Timeline(FakeDevice):
    """Shows screens[i][1] from the second screens[i][0] on; dumps take 0.1 s."""

    def __init__(self, *screens):
        super().__init__()
        self.screens, self.now = screens, 0.0
        self.shown = []  # what each screenshot showed

    def current(self):
        return [xml for at, xml in self.screens if at <= self.now][-1]

    def dump_hierarchy(self):
        self.calls.append(("dump_hierarchy",))
        xml = self.current()
        self.now += 0.1
        return xml

    def screenshot(self, format=None):
        self.now += 0.2
        self.shown.append(self.current())
        return super().screenshot(format)

    def sleep(self, seconds):
        self.now += seconds

    def dumps_taken(self):
        return self.calls.count(("dump_hierarchy",))


def _timed(dev):
    return AdbDriver("s", device=dev, sleep=dev.sleep, clock=lambda: dev.now)


LAUNCH = Action(type="launch_app", package=APP, cold=True, source="atlas")
FORM = _screen("Date", "Continuer", clickable=True)


def test_screen_changing_during_the_screenshot_is_observed_again():
    dev = Timeline((0, _screen("Chargement")), (0.55, FORM))
    obs = _timed(dev).observe()
    assert obs.ui_dump == FORM and dev.shown[-1] == FORM


def test_ordinary_screen_costs_one_extra_dump():
    dev = Timeline((0, FORM))
    assert _timed(dev).observe().ui_dump == FORM
    assert dev.dumps_taken() == 3 and len(dev.shown) == 1


def test_screen_that_never_settles_ends_with_a_consistent_pair():
    screens = [(i * 0.25, _screen(*"abcdef"[: 1 + i % 5])) for i in range(200)]
    dev = Timeline(*screens)
    obs = _timed(dev).observe(settle_timeout=3)
    assert dev.now < 5
    assert len(dev.shown) <= 10
    assert obs.ui_dump in (x for _, x in screens)


def test_invalid_dump_after_the_screenshot_keeps_the_valid_one():
    dev = FakeDevice(dumps=[FORM, FORM, "", FORM, FORM])
    assert driver(dev, clock=lambda: 0.0).observe().ui_dump == FORM
    now = iter(range(100))
    dev = FakeDevice(dumps=[FORM, FORM, ""])
    obs = driver(dev, clock=lambda: float(next(now))).observe(settle_timeout=1)
    assert obs.ui_dump == FORM


def test_bare_skeleton_after_a_launch_is_waited_for():
    dev = Timeline((0, _screen()), (8, FORM))
    drv = _timed(dev)
    drv.execute(LAUNCH)
    obs = drv.observe()
    assert obs.ui_dump == FORM and dev.shown[-1] == FORM
    assert 8 <= dev.now < 10


def test_opaque_app_is_only_slower_on_the_first_observation():
    dev = Timeline((0, _screen()))
    drv = _timed(dev)
    drv.execute(LAUNCH)
    assert drv.observe().ui_dump == _screen()
    assert 11 <= dev.now <= 13.5
    before = dev.now
    drv.observe()
    assert dev.now - before < 1.5


@pytest.mark.parametrize(
    "xml", [_screen("Bonjour"), _screen("", clickable=True), _screen(package="com.b")]
)
def test_launch_showing_something_is_not_waited_for(xml):
    dev = Timeline((0, xml))
    dev.app_current = lambda: {
        "package": "com.b" if "com.b" in xml else APP,
        "activity": ".M",
    }
    drv = _timed(dev)
    drv.execute(LAUNCH)
    drv.observe()
    assert dev.now < 1.5


def test_skeleton_without_a_launch_is_not_waited_for():
    dev = Timeline((0, _screen()))
    _timed(dev).observe()
    assert dev.now < 1.5
