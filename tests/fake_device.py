"""Fake uiautomator2 device shared by driver and CLI tests."""

import io
from pathlib import Path

from PIL import Image

SIZE = (1080, 2400)
FIXTURES = Path(__file__).parent / "fixtures" / "dumps"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def png(size=(10, 10)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "navy").save(buf, format="PNG")
    return buf.getvalue()


class Out:
    def __init__(self, output=""):
        self.output = output


class FakeDevice:
    """Records every call as a tuple in .calls; dumps are served from a list."""

    def __init__(self, dumps=None, shell_out=None):
        self.calls = []
        self.dumps = list(dumps or [read_fixture("conversation_empty.xml")])
        self.shell_out = shell_out or {}
        self.fail_on = None

    def _maybe_fail(self, name):
        if self.fail_on == name:
            raise RuntimeError(f"{name} exploded")

    def dump_hierarchy(self):
        self.calls.append(("dump_hierarchy",))
        return self.dumps.pop(0) if len(self.dumps) > 1 else self.dumps[0]

    def screenshot(self, format=None):
        self.calls.append(("screenshot", format))
        return png((10, 10))

    def app_current(self):
        self.calls.append(("app_current",))
        return {"package": "com.example.app", "activity": ".Main"}

    def window_size(self):
        return SIZE

    def shell(self, cmd):
        self.calls.append(("shell", cmd))
        text = " ".join(cmd) if isinstance(cmd, list) else cmd
        for key, out in self.shell_out.items():
            if key in text:
                return Out(out)
        return Out("")

    def send_keys(self, text, clear=False):
        self._maybe_fail("send_keys")
        self.calls.append(("send_keys", text))

    def click(self, x, y):
        self._maybe_fail("click")
        self.calls.append(("click", x, y))

    def long_click(self, x, y):
        self.calls.append(("long_click", x, y))

    def swipe(self, x1, y1, x2, y2, duration=0.1):
        self.calls.append(("swipe", x1, y1, x2, y2))

    def press(self, key):
        self.calls.append(("press", key))

    def app_start(self, pkg, stop=False):
        if stop:  # cold start (task 18): recorded apart from a warm start
            self._maybe_fail("app_start_stop")
            self.calls.append(("app_start", pkg, "stop"))
        else:
            self.calls.append(("app_start", pkg))

    def push(self, local, remote):
        self.calls.append(("push", local, remote))
