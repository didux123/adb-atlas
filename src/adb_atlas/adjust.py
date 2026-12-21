"""`adjust` (task 22): set a wheel, picker or +/- stepper to a target value without
the AI. Pure helpers: date-part parsing, reading the value a control shows, and
the calibration loop (one action → how much the value moved → how many more).

Vocabulary: a *move* is one action in one physical direction (`sign` +1: finger
"up"/"left" on a wheel, the "+" button; -1: the opposite) with one *gear*
("coarse": a swipe over the whole wheel, or a button tap; "fine": a short swipe
over the centre item only). Each gear's delta (value change per +1 move) is
measured, never assumed: it may be negative, uneven, or zero.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Literal

from adb_atlas.screen.parse import UiNode, iter_nodes

AdjustPart = Literal["year", "month", "day", "hour", "minute", "whole"]
Orientation = Literal["vertical", "horizontal"]
Gear = Literal["coarse", "fine"]

MAX_ACTIONS = 60  # numeric values
MAX_TEXT_ACTIONS = 24  # text values (month names...)
MAX_REVERSALS = 3
MAX_STALLS = 2  # a calibrated move that changed nothing, in a row

_INT = re.compile(r"-?\d+")
_TIME = r"(?:[T ,]+(\d{1,2}):(\d{2})(?::\d{2})?)?"
# a/b/yyyy, a-b-yyyy, a.b.yyyy (day-first unless b cannot be a month)
_DMY = re.compile(rf"^(\d{{1,2}})([/.-])(\d{{1,2}})\2(\d{{4}}){_TIME}$")
_YMD = re.compile(rf"^(\d{{4}})-(\d{{1,2}})-(\d{{1,2}}){_TIME}$")
_HM = re.compile(r"^(\d{1,2}):(\d{2})(?::\d{2})?$")


# ---- target parsing ----------------------------------------------------------------


def _date_fields(text: str) -> dict[str, int] | None:
    """year/month/day (and hour/minute) of a date or time, else None.

    Formats: dd/mm/yyyy, d/m/yyyy, dd-mm-yyyy, dd.mm.yyyy (day-first; an
    ambiguous a/b/yyyy whose b cannot be a month, b > 12, is read month-first),
    yyyy-mm-dd, each optionally followed by hh:mm; or hh:mm alone."""
    raw = text.strip()
    out: dict[str, int] = {}
    m = _YMD.match(raw)
    if m:
        out = {"year": int(m[1]), "month": int(m[2]), "day": int(m[3])}
        hour, minute = m[4], m[5]
    elif m := _DMY.match(raw):
        a, b = int(m[1]), int(m[3])
        day, month = (b, a) if b > 12 >= a else (a, b)
        out = {"year": int(m[4]), "month": month, "day": day}
        hour, minute = m[5], m[6]
    elif m := _HM.match(raw):
        hour, minute = m[1], m[2]
    else:
        return None
    if hour is not None:
        out["hour"], out["minute"] = int(hour), int(minute)
    if not (1 <= out.get("month", 1) <= 12 and 1 <= out.get("day", 1) <= 31):
        return None
    if not (0 <= out.get("hour", 0) <= 23 and 0 <= out.get("minute", 0) <= 59):
        return None
    return out


def date_part(text: str, part: AdjustPart) -> int | None:
    """The number `part` designates in `text`, else None (then: text path).

    "whole": the one integer the text holds ("3", "70 kg"); a text with none or
    several (a date) has no whole number."""
    if part == "whole":
        found = _INT.findall(text)
        return int(found[0]) if len(found) == 1 else None
    fields = _date_fields(text)
    return None if fields is None else fields.get(part)


def first_int(text: str) -> int | None:
    m = _INT.search(text)
    return int(m.group(0)) if m else None


def read_number(text: str, part: AdjustPart) -> int | None:
    """A shown value as a number: the part of a whole date shown in one node
    ("15/03/2008", part year → 2008), else the first integer of the text."""
    if part != "whole":
        value = date_part(text, part)
        if value is not None:
            return value
    return first_int(text)


def normalize(text: str) -> str:
    """Case-, diacritics- and spacing-insensitive form (display comparison)."""
    decomposed = unicodedata.normalize("NFKD", text)
    bare = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(bare.casefold().split()).strip(" .")


# ---- reading a control -------------------------------------------------------------


def node_text(node: UiNode) -> str:
    return node.text or node.content_desc


def _centre(bounds: tuple[int, int, int, int]) -> tuple[float, float]:
    x1, y1, x2, y2 = bounds
    return (x1 + x2) / 2, (y1 + y2) / 2


def wheel_item(wheel: UiNode) -> UiNode | None:
    """The item a wheel shows as its value: the `selected` descendant with a
    text, else the text-bearing descendant whose centre is closest to the
    wheel's centre."""
    items = [n for n in iter_nodes(wheel) if n is not wheel and node_text(n)]
    if not items:
        return None
    selected = [n for n in items if n.selected]
    if selected:
        return selected[0]
    cx, cy = _centre(wheel.bounds)

    def distance(n: UiNode) -> float:
        x, y = _centre(n.bounds)
        return math.hypot(x - cx, y - cy)

    return min(items, key=distance)


def is_descendant(node: UiNode, ancestor: UiNode) -> bool:
    cur = node.parent
    while cur is not None:
        if cur is ancestor:
            return True
        cur = cur.parent
    return False


def value_node(value: UiNode | None, control: UiNode | None) -> UiNode | None:
    """The node whose text is the current value. A scrollable wheel (the value
    node itself, or the swiped control holding it) shows its centre item."""
    wheel = None
    if value is not None and value.scrollable:
        wheel = value
    elif (
        control is not None
        and control.scrollable
        and (value is None or is_descendant(value, control))
    ):
        wheel = control
    if wheel is not None:
        return wheel_item(wheel)
    return value


def fine_bounds(
    control: UiNode, orientation: Orientation
) -> tuple[int, int, int, int] | None:
    """A short swipe for one item: the centre item's bounds, when the control
    is a wheel whose item is clearly smaller than the wheel along its axis."""
    item = wheel_item(control)
    if item is None:
        return None
    x1, y1, x2, y2 = item.bounds
    cx1, cy1, cx2, cy2 = control.bounds
    if orientation == "vertical":
        size, whole = y2 - y1, cy2 - cy1
    else:
        size, whole = x2 - x1, cx2 - cx1
    if size <= 0 or whole <= 0 or size > 0.6 * whole:
        return None
    return item.bounds


# ---- calibration -------------------------------------------------------------------


@dataclass(frozen=True)
class Move:
    gear: Gear
    sign: int  # +1 / -1, physical direction
    planned: int | None = None  # moves still planned, this one included


@dataclass(frozen=True)
class Done:
    pass


@dataclass(frozen=True)
class Failure:
    reason: str


Decision = Move | Done | Failure

UNCHANGED = "adjust failed: value did not change"


def _sign(x: float) -> int:
    return 1 if x > 0 else -1


@dataclass
class _Moves:
    """What every decider shares: guards and the last move."""

    max_actions: int
    actions: int = 0
    reversals: int = 0
    last_move: Move | None = None
    aimed_sign: int = 0  # sign of the last move made toward a known target

    def _guard(self) -> Failure | None:
        if self.actions >= self.max_actions:
            return Failure(
                f"adjust failed: {self.max_actions} actions without reaching the value"
            )
        return None

    def _commit(self, move: Move, aimed: bool) -> Decision:
        if aimed:
            if self.aimed_sign and move.sign != self.aimed_sign:
                self.reversals += 1
                if self.reversals > MAX_REVERSALS:
                    return Failure(
                        "adjust failed: the value oscillates around the target "
                        f"({MAX_REVERSALS} reversals)"
                    )
            self.aimed_sign = move.sign
        self.actions += 1
        self.last_move = move
        return move


@dataclass
class NumericCalibrator(_Moves):
    """Numeric value: calibrate the coarse gear with one trial move (the opposite
    direction if nothing changed), then as many coarse moves as fit in what is
    left (never more: an even wheel never overshoots), then the fine gear
    (calibrated the same way) or ±1 coarse move until equal."""

    target: int = 0
    fine: bool = False  # a fine gear exists (wheel with a smaller centre item)
    buttons: bool = False  # +/- buttons: the first trial goes toward the target
    max_actions: int = MAX_ACTIONS
    last_value: int | None = None
    stalls: int = 0
    sums: dict[str, float] = field(default_factory=lambda: {"coarse": 0, "fine": 0})
    counts: dict[str, int] = field(default_factory=lambda: {"coarse": 0, "fine": 0})
    dead: set[tuple[str, int]] = field(default_factory=set)  # trials that did nothing

    def delta(self, gear: Gear) -> float | None:
        n = self.counts[gear]
        return self.sums[gear] / n if n else None

    def step(self, value: int) -> Decision:
        move = self.last_move
        if move is not None and self.last_value is not None:
            change = value - self.last_value
            if change:
                self.sums[move.gear] += change * move.sign
                self.counts[move.gear] += 1
                self.stalls = 0
            elif self.counts[move.gear] == 0:  # a trial that did nothing
                self.dead.add((move.gear, move.sign))
                if move.gear == "fine":
                    self.fine = False  # too short to move the wheel
            else:
                self.stalls += 1
        self.last_value = value
        if value == self.target:
            return Done()
        if self.stalls >= MAX_STALLS:
            return Failure(UNCHANGED)
        guard = self._guard()
        if guard is not None:
            return guard
        rem = self.target - value
        coarse = self.delta("coarse")
        if coarse is None:  # calibrate: one trial, then the opposite direction
            first = _sign(rem) if self.buttons else 1
            for sign in (first, -first):
                if ("coarse", sign) not in self.dead:
                    return self._commit(Move("coarse", sign), aimed=False)
            return Failure(UNCHANGED)
        k = math.trunc(rem / coarse)
        if k:
            return self._commit(Move("coarse", _sign(k), abs(k)), aimed=True)
        toward = _sign(rem / coarse)
        if self.fine:
            fine = self.delta("fine")
            if fine is None:
                return self._commit(Move("fine", toward), aimed=False)
            k = math.trunc(rem / fine)
            sign = _sign(k) if k else _sign(rem / fine)
            return self._commit(Move("fine", sign, max(abs(k), 1)), aimed=True)
        return self._commit(Move("coarse", toward, 1), aimed=True)


@dataclass
class TextStepper(_Moves):
    """Text value (month names...): one move at a time until the shown value
    equals `display` (case/diacritics-insensitive). A first move that changes
    nothing is tried the other way; the end of a list reverses the direction;
    coming back to a value already seen in this direction (a cyclic wheel went
    round) is a failure."""

    display: str = ""
    gear: Gear = "coarse"
    first_sign: int = 1
    max_actions: int = MAX_TEXT_ACTIONS
    last_value: str | None = None
    moved: bool = False
    sign: int = 0
    dead: set[int] = field(default_factory=set)
    seen: list[str] = field(default_factory=list)  # since the last reversal

    def step(self, value: str) -> Decision:
        norm = normalize(value)
        if norm == normalize(self.display):
            return Done()
        if self.last_move is not None and self.last_value is not None:
            if norm == self.last_value:
                if not self.moved:  # nothing ever changed: other way, then give up
                    self.dead.add(self.sign)
                    self.sign = 0
                else:  # end of a list: reverse
                    self.sign = -self.sign
                    self.reversals += 1
                    self.seen = []
                    if self.reversals > MAX_REVERSALS:
                        return Failure(f"adjust failed: {self.display!r} not found")
            else:
                self.moved = True
                if norm in self.seen:  # went all the way round
                    return Failure(f"adjust failed: {self.display!r} not found")
        self.last_value = norm
        self.seen.append(norm)
        guard = self._guard()
        if guard is not None:
            return guard
        if self.sign == 0:
            choices = [
                s for s in (self.first_sign, -self.first_sign) if s not in self.dead
            ]
            if not choices:
                return Failure(UNCHANGED)
            self.sign = choices[0]
        self.actions += 1
        self.last_move = Move(self.gear, self.sign)
        return self.last_move
