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

from adb_atlas.contract import Action, Observation, Outcome
from adb_atlas.screen.fingerprint import compute_fingerprint
from adb_atlas.screen.parse import InvalidDump, local_state, parse_dump
from adb_atlas.screen.selector import resolve_selector

REMOTE_DIR = "/sdcard/Pictures/AdbAtlas"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_VERSION = re.compile(r"versionName=(\S+)")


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

    @property
    def device(self) -> Any:
        if self._device is None:  # lazy: connecting installs helper APKs on the phone
            import uiautomator2

            self._device = uiautomator2.connect(self.serial)
        return self._device

    # ---- observation -----------------------------------------------------------------

    def _shell(self, *cmd: str) -> str:
        try:
            return (self.device.shell(list(cmd)).output or "").strip()
        except Exception:  # noqa: BLE001  # best effort: locale/version are optional
            return ""

    def _stable_key(
        self, xml: str, package: str, activity: str | None, size
    ) -> tuple | None:
        try:
            root = parse_dump(xml)
        except InvalidDump:
            return None  # not stable yet
        fp = compute_fingerprint(root, package, activity, size)
        return (fp.key, local_state(root))

    def _app_version(self, package: str) -> str | None:
        if package not in self._versions:
            match = _VERSION.search(self._shell("dumpsys", "package", package))
            self._versions[package] = match.group(1) if match else None
        return self._versions[package]

    @staticmethod
    def _png(data: bytes | None) -> bytes | None:
        if not data or data.startswith(_PNG_MAGIC):
            return data
        from PIL import Image

        buf = io.BytesIO()
        with Image.open(io.BytesIO(data)) as image:
            image.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()

    def observe(self, settle_timeout: float = 5.0) -> Observation:
        d = self.device
        size = tuple(d.window_size())
        deadline = self._clock() + settle_timeout
        previous: tuple | None = None
        while True:
            xml = d.dump_hierarchy()
            current = d.app_current()
            package = current.get("package") or ""
            activity = current.get("activity")
            key = self._stable_key(xml, package, activity, size)
            if key is not None and key == previous:
                break
            previous = key
            if self._clock() >= deadline:
                break
            self._sleep(0.3)
        shot = self._png(d.screenshot(format="raw"))
        locale = self._shell("getprop", "persist.sys.locale") or self._shell(
            "getprop", "ro.product.locale"
        )
        version = self._app_version(package) if package else None
        return Observation(
            ui_dump=xml,
            screenshot=shot,
            package=package,
            activity=activity,
            screen_size=(size[0], size[1]),
            locale=locale or None,
            app_version=version,
        )

    # ---- execution -------------------------------------------------------------------

    def execute(self, action: Action) -> Outcome:
        try:
            self._execute(action)
        except _TypeFailed as e:
            return Outcome(ok=False, error=str(e))
        except Exception as e:  # noqa: BLE001  # any device failure is reported, never raised
            return Outcome(ok=False, error=str(e) or type(e).__name__)
        return Outcome(ok=True)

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

    def _swipe(self, direction: str) -> None:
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
                # never echo the message: it could contain the typed (secret) text
                raise _TypeFailed(f"type_text failed: {type(e).__name__}") from None
        elif a.type == "swipe":
            if a.direction is None:
                raise ValueError("swipe: no direction")
            self._swipe(a.direction)
        elif a.type in ("back", "home"):
            d.press(a.type)
        elif a.type == "launch_app":
            if not a.package:
                raise ValueError("launch_app: no package")
            d.app_start(a.package)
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
