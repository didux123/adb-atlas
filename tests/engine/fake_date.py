"""A fake birthdate page (task 22, fix round 1), as measured on a real phone:
three sibling wheels without any child or text, whose value is shown only in a
separate, editable text field holding the whole date ("December 22, 2016"), and a
placeholder there until a wheel moves.

Finger up increases. A swipe moves by its length relative to the wheel (`rows`).
Month and day are cyclic, the day is clamped to the month's length. Tapping
"Continuer" submits the shown date (`submitted`) and opens a "Merci" screen.

- `drifts`: rows each swipe still moves later (at the next wait or swipe): the
  value read right after the swipe is not the final one;
- `live`: the year moves at every wait, forever;
- `frozen`: the field keeps its placeholder whatever moves;
- `stuck`: wheels that do not move;
- `refusals`: taps on "Continuer" that do nothing;
- `popup`: a dialog shows after the first wait.
"""

from __future__ import annotations

from calendar import monthrange
from collections import deque

from fake_device import FakeDevice
from fake_wheel import APP, _b

from adb_atlas.drivers.adb import AdbDriver

NAMES = ["January", "February", "March", "April", "May", "June", "July", "August",
         "September", "October", "November", "December"]  # fmt: skip
WHEELS = {
    "month": (100, 1000, 260, 1266),
    "day": (400, 1000, 560, 1266),
    "year": (700, 1000, 860, 1266),
}
FIELD = (100, 500, 980, 640)
SUBMIT = (100, 2100, 980, 2250)
CLOSE = (300, 1300, 780, 1420)
HINT = "Anniversaire"


def _n(cls, bounds, *, rid="", text="", desc="", hint="", clickable=False,
       scrollable=False, password=False) -> str:  # fmt: skip
    return (
        f'<node text="{text}" hint="{hint}" content-desc="{desc}" '
        f'resource-id="{rid and APP + ":id/" + rid}" class="android.widget.{cls}" '
        f'package="{APP}" clickable="{str(clickable).lower()}" enabled="true" '
        f'focusable="{str(password).lower()}" password="{str(password).lower()}" '
        f'scrollable="{str(scrollable).lower()}" bounds="{_b(bounds)}" />'
    )


class FakeDatePicker(FakeDevice):
    def __init__(
        self,
        year=2024,
        month=12,
        day=22,
        *,
        touched=True,
        drifts=(),
        live=False,
        frozen=False,
        popup=False,
        password=False,
        hint=HINT,
        stuck=(),
        refusals=0,
    ) -> None:
        super().__init__()
        self.year, self.month, self.day = year, month, day
        self.touched = touched  # False: the placeholder is shown
        self.drifts = deque(drifts)
        self.late: tuple[str, int] | None = None
        self.live, self.frozen, self.password = live, frozen, password
        self.popup = popup
        self.popup_shown = False
        self.hint = hint
        self.stuck = set(stuck)
        self.refusals = refusals
        self.waits = 0
        self.swipes: list[tuple[str, str, float]] = []  # wheel, finger, length
        self.submitted: tuple[int, int, int] | None = None
        self.now = 0.0

    @property
    def date(self) -> tuple[int, int, int]:
        return self.year, self.month, self.day

    def xml(self) -> str:
        if self.popup_shown:
            body = _n("TextView", (200, 1000, 880, 1200), rid="ask", text="Un avis ?")
            body += _n("Button", CLOSE, rid="close", text="Fermer", clickable=True)
        elif self.submitted:
            body = _n("TextView", (40, 300, 1040, 400), rid="thanks", text="Merci")
            body += _n("Button", (100, 600, 980, 750), rid="go", text="Commencer",
                       clickable=True)  # fmt: skip
        else:
            shown = f"{NAMES[self.month - 1]} {self.day}, {self.year}"
            if self.frozen or not self.touched:
                shown = HINT
            body = _n("EditText", FIELD, rid="field", text=shown, hint=self.hint,
                      clickable=True, password=self.password)  # fmt: skip
            for part, bounds in WHEELS.items():
                body += _n("SeekBar", bounds, desc=f"Roue {part}", scrollable=True)
            body += _n("Button", SUBMIT, rid="submit", text="Continuer", clickable=True)
        return (
            '<hierarchy rotation="0"><node class="android.widget.FrameLayout" '
            f'package="{APP}" bounds="[0,0][1080,2400]">{body}</node></hierarchy>'
        )

    def dump_hierarchy(self):
        return self.xml()

    def app_current(self):
        return {"package": APP, "activity": ".Birthdate"}

    def _move(self, part: str, rows: int) -> None:
        if part == "year":
            self.year = min(max(self.year + rows, 1900), 2026)
        elif part == "month":
            self.month = (self.month - 1 + rows) % 12 + 1
        else:
            length = monthrange(self.year, self.month)[1]
            self.day = (self.day - 1 + rows) % length + 1
        self.day = min(self.day, monthrange(self.year, self.month)[1])

    def _settle(self) -> None:
        late, self.late = self.late, None
        if late is not None:
            self._move(*late)

    @staticmethod
    def rows(length: float) -> int:
        """Real phone: 0.7 of the wheel → 2 rows, 0.2 to 0.4 → 1, 0.14 → 0."""
        return 2 if length >= 0.6 else 1 if length >= 0.18 else 0

    def swipe(self, x1, y1, x2, y2, duration=0.1):
        super().swipe(x1, y1, x2, y2, duration)
        self._settle()
        part = next(p for p, b in WHEELS.items() if b[0] <= x1 <= b[2])
        length = abs(y2 - y1) / (WHEELS[part][3] - WHEELS[part][1])
        sign = 1 if y2 < y1 else -1
        self.swipes.append((part, "up" if sign > 0 else "down", round(length, 2)))
        rows = 0 if part in self.stuck else self.rows(length)
        if rows:
            self.touched = True
            self._move(part, sign * rows)
        if self.drifts:
            self.late = (part, sign * self.drifts.popleft())

    def click(self, x, y):
        super().click(x, y)
        if self.popup_shown:
            if CLOSE[1] <= y <= CLOSE[3]:
                self.popup_shown = False
        elif y >= SUBMIT[1] and self.refusals:
            self.refusals -= 1
        elif y >= SUBMIT[1]:
            self.submitted = self.date

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if seconds < 1.0:  # the driver's own polling
            return
        self.waits += 1
        self._settle()
        if self.live:
            self._move("year", -1)
        if self.popup and self.waits == 1:
            self.popup_shown = True

    def driver(self) -> AdbDriver:
        return AdbDriver("fake", device=self, sleep=self.sleep, clock=lambda: self.now)
