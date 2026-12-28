"""ADB test driver built on uiautomator2.

Lets Atlas be exercised end to end on a phone. In production the calling tool
executes the actions itself.
"""

from __future__ import annotations

import io
import posixpath
import re
import time
from collections.abc import Callable
from typing import Any

from adb_atlas.contract import Action, AppInfo, DeviceInfo, Observation, Outcome
from adb_atlas.screen.fingerprint import compute_fingerprint
from adb_atlas.screen.parse import (
    InvalidDump,
    UiNode,
    iter_nodes,
    local_state,
    parse_dump,
)
from adb_atlas.screen.selector import resolve_selector

REMOTE_DIR = "/sdcard/Pictures/AdbAtlas"
# SecurityException "... requires INJECT_EVENTS permission" (MIUI default)
INJECT_REFUSED = (
    "input injection refused by the phone "
    "(MIUI: enable 'USB debugging (Security settings)')"
)
# after a swipe, how long observe() waits at most for the texts to stop changing (a
# wheel or list still rolling); a live feed never stops, so well below its timeout
TEXT_SETTLE = 1.5
# after launch_app, how long observe() waits at most for an app showing only bare
# containers (measured: a stable skeleton for 6 s on a cold start, then the form)
LAUNCH_SETTLE = 12.0
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_VERSION = re.compile(r"versionName=(\S+)")
# "package/activity" lines of `cmd package query-activities --brief`; anything else
# (MIUI linker warnings, priority lines, errors) is ignored
_COMPONENT = re.compile(r"^\s*([A-Za-z][\w]*(?:\.[\w]+)+)/[\w.$]+\s*$")
_LAUNCHER_QUERY = (
    "cmd",
    "package",
    "query-activities",
    "--brief",
    "-a",
    "android.intent.action.MAIN",
    "-c",
    "android.intent.category.LAUNCHER",
)


def _apps_json(apps: list[AppInfo]) -> list[dict[str, Any]]:
    """Apps as query data; "system" only when known."""
    return [
        a.model_dump(mode="json", exclude={"system"} if a.system is None else None)
        for a in apps
    ]


def _bare_skeleton(root: UiNode) -> bool:
    """Only containers: no text or description, nothing to touch or fill in."""
    return not any(
        n.text
        or n.content_desc
        or (
            not n.children
            and (n.clickable or n.long_clickable or n.checkable or n.editable)
        )
        for n in iter_nodes(root)
    )


class _TypeFailed(Exception):
    pass


class AdbDriver:
    def __init__(
        self,
        serial: str,
        device: Any = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.serial = serial
        self._device = device
        self._sleep = sleep
        self._clock = clock
        self._versions: dict[str, str | None] = {}
        self._swiped = False  # nothing observed since the last swipe
        self._launched: str | None = None  # app launched, not observed since

    @property
    def device(self) -> Any:
        if self._device is None:  # lazy: connecting installs helper APKs on the phone
            import uiautomator2

            try:
                self._device = uiautomator2.connect(self.serial)
            except Exception:  # noqa: BLE001
                # MIUI: uiautomator2's own sync push of its helper APK can fail
                # (AdbError FAIL) while the `adb push` CLI works; push it, retry once.
                self._push_helper_apk()
                self._device = uiautomator2.connect(self.serial)
        return self._device

    def _push_helper_apk(self) -> None:
        import subprocess
        from importlib.resources import as_file, files

        with as_file(files("uiautomator2") / "assets" / "u2.apk") as apk:
            subprocess.run(
                ["adb", "-s", self.serial, "push", str(apk), "/data/local/tmp/u2.apk"],
                check=False,
                capture_output=True,
            )

    # ---- observation -----------------------------------------------------------------

    def _shell(self, *cmd: str) -> str:
        try:
            return (self.device.shell(list(cmd)).output or "").strip()
        except Exception:  # noqa: BLE001  # best effort: locale/version are optional
            return ""

    def _stable_key(
        self, xml: str, package: str, activity: str | None, size, texts: bool = False
    ) -> tuple | None:
        """What must stop changing: structure and local state, plus with `texts`
        every text and description shown."""
        try:
            root = parse_dump(xml)
        except InvalidDump:
            return None  # not stable yet
        fp = compute_fingerprint(root, package, activity, size)
        key = (fp.key, local_state(root))
        if texts:
            return (*key, tuple((n.text, n.content_desc) for n in iter_nodes(root)))
        return key

    @staticmethod
    def _loading(xml: str, package: str, launched: str) -> bool:
        """The app just launched shows nothing but bare containers yet."""
        try:
            return package == launched and _bare_skeleton(parse_dump(xml))
        except InvalidDump:
            return False

    def _app_version(self, package: str) -> str | None:
        if package not in self._versions:
            match = _VERSION.search(self._shell("dumpsys", "package", package))
            self._versions[package] = match.group(1) if match else None
        return self._versions[package]

    def _locale(self) -> str | None:
        return (
            self._shell("getprop", "persist.sys.locale")
            or self._shell("getprop", "ro.product.locale")
            or None
        )

    def _packages(self, *flags: str) -> set[str]:
        """`pm list packages [flags]` (lines "package:NAME"; noise ignored)."""
        out = set()
        for line in self._shell("pm", "list", "packages", *flags).splitlines():
            line = line.strip()
            if line.startswith("package:") and len(line) > len("package:"):
                out.add(line[len("package:") :])
        return out

    def _launchable(self) -> list[AppInfo] | None:
        """Launchable apps (launcher activities), else every package with
        third-party ones first; None if neither command lists anything."""
        found: dict[str, None] = {}
        for line in self._shell(*_LAUNCHER_QUERY).splitlines():
            match = _COMPONENT.match(line)
            if match:
                found[match.group(1)] = None
        if found:
            return [self._app(p) for p in sorted(found)]
        third = self._packages("-3")  # old Android or odd ROM: every package
        every = self._packages() | third
        if not every:
            return None
        order = sorted(every, key=lambda p: (p not in third, p))
        return [self._app(p, system=p not in third) for p in order]

    def _app(self, package: str, system: bool | None = None) -> AppInfo:
        return AppInfo(
            package=package, version=self._versions.get(package), system=system
        )

    def device_info(self) -> DeviceInfo:
        """Profile of the phone. App versions only when already cached (no
        dumpsys per app)."""
        apps = self._launchable()
        size = tuple(self.device.window_size())
        return DeviceInfo(
            model=self._shell("getprop", "ro.product.model") or None,
            manufacturer=self._shell("getprop", "ro.product.manufacturer") or None,
            android_version=self._shell("getprop", "ro.build.version.release") or None,
            locale=self._locale(),
            screen_size=(size[0], size[1]),
            apps=apps,
        )

    @staticmethod
    def _png(data: Any) -> bytes | None:
        """PNG bytes from uiautomator2's screenshot (a PIL image, or encoded bytes)."""
        if data is None:
            return None
        from PIL import Image

        buf = io.BytesIO()
        if isinstance(data, Image.Image):  # uiautomator2 >= 3 returns a PIL image
            data.convert("RGB").save(buf, format="PNG")
            return buf.getvalue()
        if not data or data.startswith(_PNG_MAGIC):
            return data
        with Image.open(io.BytesIO(data)) as image:
            image.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()

    def observe(self, settle_timeout: float = 5.0) -> Observation:
        """The screen once it stopped changing (at most `settle_timeout` s), as a
        dump and a screenshot of the same moment: dumped again after the
        screenshot, observed again when the screen changed in between."""
        d = self.device
        size = tuple(d.window_size())
        start = self._clock()
        deadline = start + settle_timeout
        text_deadline: float | None = None  # counted from the first dump
        swiped, self._swiped = self._swiped, False
        launched, self._launched = self._launched, None
        previous: tuple | None = None
        while True:
            while True:
                xml = d.dump_hierarchy()
                current = d.app_current()
                package = current.get("package") or ""
                activity = current.get("activity")
                key = self._stable_key(xml, package, activity, size, texts=swiped)
                waiting = launched is not None and self._loading(xml, package, launched)
                if waiting:  # the app may take longer, then has to settle too
                    deadline = max(deadline, start + LAUNCH_SETTLE)
                if key is not None and key == previous and not waiting:
                    break
                now = self._clock()
                if swiped and text_deadline is None:  # slow dumps: compare once anyway
                    text_deadline = now + TEXT_SETTLE
                    previous = key
                    self._sleep(0.3)
                    continue
                if swiped and text_deadline is not None and now >= text_deadline:
                    swiped = False  # texts never settle (live feed): structure only
                    stable = key is not None and previous is not None
                    if stable and key[:2] == previous[:2]:
                        break
                    key = key[:2] if key is not None else None
                previous = key
                if now >= deadline:
                    break
                self._sleep(0.3)
            shot = self._png(d.screenshot())
            after = d.dump_hierarchy()
            latest = self._stable_key(after, package, activity, size)
            if latest is None:  # not readable: keep the dump before the screenshot
                break
            if key is not None and latest == key[:2]:
                xml = after  # same screen, its texts as fresh as the screenshot
                break
            if self._clock() >= deadline:  # never settles: the latest dump, shown
                xml = after
                current = d.app_current()
                package = current.get("package") or ""
                activity = current.get("activity")
                shot = self._png(d.screenshot())
                break
            swiped, previous = False, latest
            self._sleep(0.3)
        locale = self._locale()
        version = self._app_version(package) if package else None
        return Observation(
            ui_dump=xml,
            screenshot=shot,
            package=package,
            activity=activity,
            screen_size=(size[0], size[1]),
            locale=locale,
            app_version=version,
        )

    # ---- execution -------------------------------------------------------------------

    def execute(self, action: Action) -> Outcome:
        try:
            if action.type == "query":
                return Outcome(ok=True, data=self._query(action))
            self._execute(action)
        except _TypeFailed as e:
            return Outcome(ok=False, error=str(e))
        except Exception as e:  # noqa: BLE001  # any device failure is reported, never raised
            if "INJECT_EVENTS" in str(e):  # MIUI: input injection off by default
                return Outcome(ok=False, error=INJECT_REFUSED)
            return Outcome(ok=False, error=str(e) or type(e).__name__)
        return Outcome(ok=True)

    def _query(self, action: Action) -> dict[str, Any]:
        """Answer one of the closed-list questions (never a free shell command)."""
        if action.query == "installed_apps":
            apps = self.device_info().apps
            if apps is None:
                raise RuntimeError("could not list the installed apps")
            return {"apps": _apps_json(apps)}
        if action.query == "current_app":
            current = self.device.app_current()
            return {
                "package": current.get("package"),
                "activity": current.get("activity"),
            }
        if action.query == "device_info":
            info = self.device_info()
            data = info.model_dump(mode="json", exclude={"apps"})
            data["apps"] = None if info.apps is None else _apps_json(info.apps)
            return data
        raise ValueError(f"unknown query {action.query!r}")

    def _point(self, action: Action) -> tuple[int, int] | None:
        """Where to touch: bounds centre, else re-resolved selector, else rel_point."""
        target = action.target
        if target is None:
            return None
        if target.bounds is not None:
            x1, y1, x2, y2 = target.bounds
            return (x1 + x2) // 2, (y1 + y2) // 2
        if target.selector is not None:
            d = self.device
            try:
                root = parse_dump(d.dump_hierarchy())
                node = resolve_selector(target.selector, root, {}, None)
            except InvalidDump:
                node = None
            if node is not None:
                x1, y1, x2, y2 = node.bounds
                return (x1 + x2) // 2, (y1 + y2) // 2
        if target.rel_point is not None:
            w, h = self.device.window_size()
            return int(target.rel_point[0] * w), int(target.rel_point[1] * h)
        return None

    def _swipe(
        self, direction: str, bounds: tuple[int, int, int, int] | None = None
    ) -> None:
        """Swipe inside the target element when it has bounds (a picker wheel,
        a carousel, a list), otherwise across the middle of the screen."""
        if bounds is not None and bounds[2] > bounds[0] and bounds[3] > bounds[1]:
            x1, y1, x2, y2 = bounds
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            dx = max(int((x2 - x1) * 0.35), 20)
            dy = max(int((y2 - y1) * 0.35), 20)
        else:
            w, h = self.device.window_size()
            cx, cy = w // 2, h // 2
            dx, dy = int(w * 0.3), int(h * 0.2)
        # "direction" is the direction the FINGER moves (see Action.direction,
        # AiAction.direction and the navigator system prompt)
        x1, y1, x2, y2 = {
            "up": (cx, cy + dy, cx, cy - dy),
            "down": (cx, cy - dy, cx, cy + dy),
            "left": (cx + dx, cy, cx - dx, cy),
            "right": (cx - dx, cy, cx + dx, cy),
        }[direction]
        self.device.swipe(x1, y1, x2, y2, 0.3)

    def _cold_start(self, package: str) -> None:
        """Force-stop then start: the app opens on its main screen, not the one it
        would resume. Falls back to `am force-stop` + start if app_start(stop=True)
        fails."""
        d = self.device
        try:
            d.app_start(package, stop=True)
        except Exception:  # noqa: BLE001  # older uiautomator2 / odd ROMs
            d.shell(["am", "force-stop", package])
            d.app_start(package)

    def _type_with_helper(self, text: str) -> None:
        """Recent Android versions (seen on 16) removed what uiautomator2 clears a
        field with, unless its own keyboard is there: install it, type again."""
        try:
            self.device.set_input_ime(True)
            self.device.send_keys(text, clear=True)
        except Exception as e:  # noqa: BLE001
            # never echo the message: it could contain the typed (secret) text
            raise _TypeFailed(f"type_text failed: {type(e).__name__}") from None

    def _execute(self, a: Action) -> None:
        d = self.device
        if a.type in ("tap", "long_press"):
            point = self._point(a)
            if point is None:
                raise ValueError(f"{a.type}: no location to touch")
            (d.click if a.type == "tap" else d.long_click)(*point)
        elif a.type == "type_text":
            point = self._point(a)
            if point is not None:
                d.click(*point)  # focus the field
            try:
                d.send_keys(a.text or "", clear=True)
            except Exception as e:  # noqa: BLE001
                if "INJECT_EVENTS" in str(e):  # MIUI: input injection off
                    raise _TypeFailed(INJECT_REFUSED) from None
                # never echo the message: it could contain the typed (secret) text
                if type(e).__name__ != "RPCUnknownError":
                    raise _TypeFailed(f"type_text failed: {type(e).__name__}") from None
                self._type_with_helper(a.text or "")
        elif a.type == "swipe":
            if a.direction is None:
                raise ValueError("swipe: no direction")
            self._swiped = True
            self._swipe(a.direction, a.target.bounds if a.target else None)
        elif a.type in ("back", "home"):
            d.press(a.type)
        elif a.type == "launch_app":
            if not a.package:
                raise ValueError("launch_app: no package")
            if a.cold:
                self._cold_start(a.package)
            else:
                d.app_start(a.package)
            self._launched = a.package
        elif a.type == "wait":
            self._sleep(1.0)
        elif a.type == "push_file":
            if not a.file_path:
                raise ValueError("push_file: no file_path")
            remote = posixpath.join(REMOTE_DIR, posixpath.basename(a.file_path))
            d.push(a.file_path, remote)
            d.shell(
                [
                    "am",
                    "broadcast",
                    "-a",
                    "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                    "-d",
                    f"file://{remote}",
                ]
            )
        else:  # need_variable / done / failed
            raise ValueError(f"{a.type} is not executable")
