"""A fake phone showing a picker (task 22): its dump is rewritten after every
swipe/tap, the shown value moving by a fixed or uneven delta per action.

- "wheel": a scrollable year wheel (5 items, the centre one is the value);
  a long swipe (whole wheel) moves by the next `coarse` delta, a short one
  (centre item only) by `fine`; finger "up" adds the delta, "down" subtracts it.
- "buttons": a value TextView ("Quantité : N") with + / - buttons.
- "months": a cyclic wheel of month names.
Tapping "Suivant" opens a "Bienvenue" screen.
"""

from __future__ import annotations

from itertools import cycle

from fake_device import FakeDevice

from adb_atlas.drivers.adb import AdbDriver
from adb_atlas.screen.parse import iter_nodes, parse_dump

APP = "com.example.signup"
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]  # fmt: skip
WHEEL = (100, 800, 980, 1400)  # centre y 1100
ITEM_H = 120
NEXT = (100, 2100, 980, 2250)
PLUS = (700, 1000, 900, 1200)
MINUS = (180, 1000, 380, 1200)
LONG_SWIPE = 300  # px: a swipe over the whole wheel is longer than this


def _b(bounds: tuple[int, int, int, int]) -> str:
    x1, y1, x2, y2 = bounds
    return f"[{x1},{y1}][{x2},{y2}]"


def _node(cls: str, bounds, *, rid: str = "", text: str = "", desc: str = "",
          clickable=False, scrollable=False, inner: str = "") -> str:  # fmt: skip
    attrs = (
        f'index="0" text="{text}" resource-id="{rid and APP + ":id/" + rid}" '
        f'class="{cls}" package="{APP}" content-desc="{desc}" checkable="false" '
        f'checked="false" clickable="{str(clickable).lower()}" enabled="true" '
        f'focusable="false" focused="false" '
        f'scrollable="{str(scrollable).lower()}" long-clickable="false" '
        f'password="false" selected="false" bounds="{_b(bounds)}"'
    )
    return f"<node {attrs}>{inner}</node>" if inner else f"<node {attrs} />"


def _screen(inner: str) -> str:
    back = _node(
        "android.widget.ImageButton", (0, 110, 140, 250), rid="up",
        desc="Retour", clickable=True,
    )  # fmt: skip
    root = _node("android.widget.FrameLayout", (0, 0, 1080, 2400), inner=back + inner)
    return (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        f'<hierarchy rotation="0">{root}</hierarchy>'
    )


class FakeWheel(FakeDevice):
    def __init__(
        self,
        value: int | str = 2008,
        *,
        mode: str = "wheel",
        coarse: list[int] | None = None,
        fine: int = 1,
        lo: int | None = None,
        hi: int = 2030,
    ) -> None:
        super().__init__()
        self.mode = mode
        self.value = MONTHS.index(value) if mode == "months" else value
        self.coarse = cycle(coarse or [1])
        self.fine = fine
        self.lo = (0 if mode == "buttons" else 1900) if lo is None else lo
        self.hi = hi
        self.screen = "picker"
        self.actions: list[tuple] = []  # ("swipe", up, long) / ("tap", name)

    # ---- what the phone shows ---------------------------------------------------------

    def shown(self) -> str:
        if self.mode == "months":
            return MONTHS[self.value % 12]
        if self.mode == "buttons":
            return f"Quantité : {self.value}"
        return str(self.value)

    def _label(self, offset: int) -> str:
        if self.mode == "months":
            return MONTHS[(self.value + offset) % 12]
        return str(self.value + offset)

    def xml(self) -> str:
        if self.screen == "done":
            return _screen(
                _node("android.widget.TextView", (40, 300, 1040, 400), rid="hello",
                      text="Bienvenue")
                + _node("android.widget.Button", (100, 600, 980, 750), rid="go",
                        text="Commencer", clickable=True)
            )  # fmt: skip
        title = _node(
            "android.widget.TextView", (40, 300, 1040, 400), rid="title",
            text="Date de naissance",
        )  # fmt: skip
        nxt = _node(
            "android.widget.Button", NEXT, rid="next", text="Suivant", clickable=True
        )
        if self.mode == "buttons":
            body = (
                _node("android.widget.Button", MINUS, rid="minus", text="-",
                      clickable=True)
                + _node("android.widget.TextView", (400, 1000, 680, 1200), rid="qty",
                        text=self.shown())
                + _node("android.widget.Button", PLUS, rid="plus", text="+",
                        clickable=True)
            )  # fmt: skip
        else:
            x1, y1, x2, _ = WHEEL
            items = "".join(
                _node(
                    "android.widget.TextView",
                    (x1, y1 + i * ITEM_H, x2, y1 + (i + 1) * ITEM_H),
                    rid="item",
                    text=self._label(i - 2),
                )
                for i in range(5)
            )
            body = _node(
                "androidx.recyclerview.widget.RecyclerView", WHEEL, rid="wheel",
                scrollable=True, inner=items,
            )  # fmt: skip
        return _screen(title + body + nxt)

    def dump_hierarchy(self):
        self.calls.append(("dump_hierarchy",))
        return self.xml()

    def app_current(self):
        self.calls.append(("app_current",))
        return {"package": APP, "activity": ".Signup"}

    # ---- what the phone does ----------------------------------------------------------

    def swipe(self, x1, y1, x2, y2, duration=0.1):
        super().swipe(x1, y1, x2, y2, duration)
        if self.screen != "picker" or self.mode == "buttons":
            return
        up, long = y2 < y1, abs(y2 - y1) >= LONG_SWIPE
        self.actions.append(("swipe", "up" if up else "down", long))
        delta = next(self.coarse) if long else self.fine
        self._move(delta if up else -delta)

    def _move(self, delta: int) -> None:
        if self.mode == "months":
            self.value = (self.value + delta) % 12
        else:
            self.value = min(max(self.value + delta, self.lo), self.hi)

    def click(self, x, y):
        super().click(x, y)

        def inside(b):
            return b[0] <= x <= b[2] and b[1] <= y <= b[3]

        if self.screen != "picker":
            return
        if inside(NEXT):
            self.actions.append(("tap", "next"))
            self.screen = "done"
        elif self.mode == "buttons" and inside(PLUS):
            self.actions.append(("tap", "plus"))
            self._move(1)
        elif self.mode == "buttons" and inside(MINUS):
            self.actions.append(("tap", "minus"))
            self._move(-1)

    def swipes(self) -> list[tuple]:
        return [a for a in self.actions if a[0] == "swipe"]


def driver(device: FakeWheel) -> AdbDriver:
    return AdbDriver("fake", device=device, sleep=lambda _s: None)


def index(device: FakeWheel, rid: str) -> int:
    """#N of the first node whose resource id ends with `rid` on the shown dump."""
    for node in iter_nodes(parse_dump(device.xml())):
        if node.resource_id.endswith(f":id/{rid}"):
            return node.index
    raise LookupError(rid)


def play(run, drv: AdbDriver, limit: int = 120) -> list:
    """observe → next_step → execute → report until done/failed (or a need)."""
    actions = []
    for _ in range(limit):
        action = run.next_step(drv.observe())
        actions.append(action)
        if action.type in ("done", "failed", "need_variable"):
            break
        run.report(drv.execute(action))
    return actions
