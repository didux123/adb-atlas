"""`adjust` (task 22): set a wheel, picker or +/- stepper to a target value without
the AI. Pure helpers: date-part parsing, reading the value a control shows, and
the calibration loop (one action → how much the value moved → how many more).

Vocabulary: a *move* is one action in one physical direction (`sign` +1: finger
"up"/"left" on a wheel, the "+" button; -1: the opposite) with one *gear*
("coarse": a swipe over the whole wheel, or a button tap; "fine": a short swipe
over a centred portion of it, whose length is searched: FineGear). Each gear's
delta (value change per +1 move) is measured, never assumed: it may be negative,
uneven, or zero, and a wrap of a cyclic wheel (59→0) is not a measure.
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
MAX_FINE_SIZES = 4  # swipe lengths tried for the fine gear
FINE_SIZE = 0.5  # first length: a portion of the wheel along its axis
MAX_RECALIBRATIONS = 3  # moves contradicting the measured direction
# a first change bigger than this may be a wrap (12→1, 9→0), not a delta
WRAP_SUSPECT = 5

_INT = re.compile(r"-?\d+")
_DIGITS = re.compile(r"\d+")
_WORD = re.compile(r"\b[^\W\d_]+\b")  # letters only ("December", not "5月")
_PART_RANGE = {"month": (1, 12), "day": (1, 31), "hour": (0, 23), "minute": (0, 59)}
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
    several (a date) has no whole number. A date with its month as a word ("Dec 22
    2001", any order) is read like a shown label: its 4-digit year, its only other
    number as the day; the month has no number."""
    if part == "whole":
        found = _INT.findall(text)
        return int(found[0]) if len(found) == 1 else None
    fields = _date_fields(text)
    if fields is None:
        if part not in ("year", "day") or not has_word(text):
            return None
        return _labelled(text, part)
    return fields.get(part)


def read_number(text: str, part: AdjustPart) -> int | None:
    """A shown value as a number, only when unambiguous, else None: never "the
    first number" of a label holding several ("December 22, 2016").

    - a whole date or time: its part, except day/month of an a/b/yyyy that
      reads both ways (03/04/2008);
    - year: the only 4-digit number;
    - day: the only other number, next to a month written as a word;
    - month: the only other number, when no word could be the month;
    - hour: the only number, without any letter ("7 PM" is 7 or 19);
    - minute, whole: the only number of the label."""
    if part == "whole":
        return date_part(text, part)
    if _date_fields(text) is not None:
        m = _DMY.match(text.strip())
        if m and part in ("day", "month"):
            a, b = int(m[1]), int(m[3])
            if a != b and max(a, b) <= 12:
                return None
        return date_part(text, part)
    return _labelled(text, part)


def _labelled(text: str, part: AdjustPart) -> int | None:
    """`part` among the numbers of a text that is no whole date (read_number)."""
    found = _DIGITS.findall(text)
    years = [n for n in found if len(n) == 4]
    if part == "year":
        return int(years[0]) if len(years) == 1 else None
    others = [n for n in found if len(n) != 4]
    if len(others) != 1 or len(years) > 1:
        return None
    worded = bool(_WORD.search(text))
    if part == "month" and worded:
        return None
    if part == "hour" and any(ch.isalpha() for ch in text):
        return None
    if years and (part in ("hour", "minute") or (part == "day" and not worded)):
        return None
    low, high = _PART_RANGE[part]
    value = int(others[0])
    return value if low <= value <= high else None


def has_word(text: str) -> bool:
    return bool(_WORD.search(text))


def normalize(text: str) -> str:
    """Case-, diacritics- and spacing-insensitive form (display comparison)."""
    decomposed = unicodedata.normalize("NFKD", text)
    bare = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(bare.casefold().split()).strip(" .")


def display_shown(display: str, label: str) -> bool:
    """`display` is the label, or whole word(s) of it ("December" in "December
    22, 2016", never "Dec"). A display without letters must be the whole label:
    a bare number inside it may be another part."""
    want, shown = normalize(display), normalize(label)
    if not want:
        return False
    if want == shown:
        return True
    if not any(ch.isalpha() for ch in want):
        return False
    return re.search(rf"(?<!\w){re.escape(want)}(?!\w)", shown) is not None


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
    node itself, or the swiped control holding it) shows its centre item, or its
    own text when it has none; so does any node without a text of its own."""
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
        item = wheel_item(wheel)
        # a description is a value only with a number ("22", not "Day picker")
        own = wheel.text or any(ch.isdigit() for ch in wheel.content_desc)
        return item or (wheel if own else None)
    if value is not None and not node_text(value):
        return wheel_item(value) or value
    return value


def fine_size(control: UiNode, orientation: Orientation) -> float:
    """First length of the fine gear, as a portion of the wheel along its axis:
    its centre item when it exposes one clearly smaller than itself, else half."""
    item = wheel_item(control)
    axis = 1 if orientation == "vertical" else 0
    whole = control.bounds[axis + 2] - control.bounds[axis]
    if item is not None and whole > 0:
        size = (item.bounds[axis + 2] - item.bounds[axis]) / whole
        if 0 < size <= 0.6:
            return size
    return FINE_SIZE


def centred_bounds(
    bounds: tuple[int, int, int, int], orientation: Orientation, size: float
) -> tuple[int, int, int, int]:
    """`bounds` reduced to a centred portion of its length along the axis."""
    x1, y1, x2, y2 = bounds
    if orientation == "vertical":
        cut = round((y2 - y1) * (1 - size) / 2)
        return x1, y1 + cut, x2, y2 - cut
    cut = round((x2 - x1) * (1 - size) / 2)
    return x1 + cut, y1, x2 - cut, y2


# ---- calibration -------------------------------------------------------------------


@dataclass(frozen=True)
class Move:
    gear: Gear
    sign: int  # +1 / -1, physical direction
    planned: int | None = None  # moves still planned, this one included
    size: float | None = None  # fine gear: portion of the wheel to swipe over


@dataclass(frozen=True)
class Done:
    pass


@dataclass(frozen=True)
class Failure:
    reason: str


@dataclass(frozen=True)
class Round(Failure):
    """A cyclic list came back to a value already seen without the target: the
    wording may be wrong (TextStepper.again goes on with another one)."""


Decision = Move | Done | Failure

UNCHANGED = "adjust failed: value did not change"


def _sign(x: float) -> int:
    return 1 if x > 0 else -1


@dataclass
class FineGear:
    """The length of a fine swipe, searched by bisection: longer when it moves
    nothing, shorter when it moves several items, MAX_FINE_SIZES in all."""

    size: float = FINE_SIZE
    low: float = 0.0
    high: float = 1.0
    tried: int = 1

    def resize(self, longer: bool) -> bool:
        """False: no length left to try."""
        if self.tried >= MAX_FINE_SIZES:
            return False
        if longer:
            self.low = self.size
        else:
            self.high = self.size
        self.size = (self.low + self.high) / 2
        self.tried += 1
        return True


@dataclass
class Revealer:
    """A value not readable yet (a placeholder): one move, then it is read again."""

    actions: int = 0

    def step(self) -> Move:
        self.actions += 1
        return Move("coarse", 1)


@dataclass
class _Moves:
    """What every decider shares: guards and the last move."""

    max_actions: int
    actions: int = 0
    reversals: int = 0
    last_move: Move | None = None
    aimed_sign: int = 0  # sign of the last move made toward a known target
    gear_size: FineGear = field(default_factory=FineGear)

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
    (calibrated the same way, its length adapted until it moves one unit) or ±1
    coarse move until equal.

    Every kept sample of a gear has the sign of the others, so a mean is never
    zero. A change of the opposite sign is a wrap or noise: the bigger of the two
    is dropped, MAX_RECALIBRATIONS times at most."""

    target: int = 0
    fine: bool = False  # a fine gear exists (a wheel)
    buttons: bool = False  # +/- buttons: the first trial goes toward the target
    max_actions: int = MAX_ACTIONS
    last_value: int | None = None
    stalls: int = 0
    recalibrations: int = 0
    sums: dict[str, float] = field(default_factory=lambda: {"coarse": 0, "fine": 0})
    counts: dict[str, int] = field(default_factory=lambda: {"coarse": 0, "fine": 0})
    dead: set[int] = field(default_factory=set)  # coarse trials that did nothing
    confirmed: bool = False  # a suspect first delta was measured a second time
    # biggest change kept, per gear
    largest: dict[str, int] = field(default_factory=lambda: {"coarse": 0, "fine": 0})
    first_pair: tuple[Gear, int, int] | None = None  # values around the first change
    # wraps (gear, low, high): the ends of the wheel, give or take a move
    wraps: list[tuple[Gear, int, int]] = field(default_factory=list)

    def delta(self, gear: Gear) -> float | None:
        n = self.counts[gear]
        return self.sums[gear] / n if n else None

    def _forget(self, *gears: Gear) -> None:
        for gear in gears:
            self.sums[gear], self.counts[gear] = 0, 0

    def _record(self, gear: Gear, change: int) -> None:
        self.sums[gear] += change
        self.counts[gear] += 1
        self.largest[gear] = max(self.largest[gear], abs(change))

    def _resize(self, longer: bool) -> None:
        self._forget("fine")
        self.fine = self.gear_size.resize(longer)

    def _measure(self, move: Move, before: int, value: int) -> Failure | None:
        """Learn from the last move."""
        change = (value - before) * move.sign
        if change == 0:
            if move.gear == "fine":
                self._resize(longer=True)
            elif self.counts["coarse"] == 0:
                self.dead.add(move.sign)
            else:
                self.stalls += 1
            return None
        self.stalls = 0
        known = self.delta(move.gear) or self.delta("coarse")
        if known is not None and (change > 0) != (known > 0):
            return self._contradiction(move, change, known, before, value)
        if self.first_pair is None:
            self.first_pair = (move.gear, min(before, value), max(before, value))
        self._record(move.gear, change)
        if (
            move.gear == "fine"
            and abs(change) > 1
            and (self.target - value) % abs(change)
        ):
            self._resize(longer=False)
        return None

    def _contradiction(
        self, move: Move, change: int, known: float, before: int, value: int
    ) -> Failure | None:
        self.recalibrations += 1
        if self.recalibrations > MAX_RECALIBRATIONS:
            return Failure("adjust failed: the value moves unpredictably")
        if abs(change) > abs(known):  # this one wrapped: not a measure
            if abs(change) > WRAP_SUSPECT:
                self.wraps.append((move.gear, min(before, value), max(before, value)))
            return None
        self._forget("coarse", "fine")
        self.largest = {"coarse": 0, "fine": 0}
        if abs(change) < abs(known):  # what was measured first was the wrap
            if abs(known) > WRAP_SUSPECT and self.first_pair is not None:
                self.wraps.append(self.first_pair)
                self.first_pair = None  # one wrap, counted once
            self._record(move.gear, change)
        return None

    def _off_wheel(self) -> Failure | None:
        """Two wraps at least showed where the wheel ends, and the target is
        beyond it each time (one alone may have skipped it: uneven moves)."""
        if len(self.wraps) < 2:
            return None
        for gear, low, high in self.wraps:
            step = self.largest[gear]  # a value less than one move away: skipped?
            if not step or low - step < self.target < high + step:
                return None
        low = min(w[1] for w in self.wraps)
        high = max(w[2] for w in self.wraps)
        return Failure(
            f"adjust failed: {self.target} is not on this control ({low} to {high})"
        )

    def _fine_move(self, sign: int, planned: int | None, aimed: bool) -> Decision:
        return self._commit(Move("fine", sign, planned, self.gear_size.size), aimed)

    def step(self, value: int) -> Decision:
        move, before = self.last_move, self.last_value
        self.last_value = value
        failed = None
        if move is not None and before is not None:
            failed = self._measure(move, before, value)
        if value == self.target:
            return Done()
        failed = failed or self._off_wheel()
        if failed is None and self.stalls >= MAX_STALLS:
            failed = Failure(UNCHANGED)
        failed = failed or self._guard()
        if failed is not None:
            return failed
        rem = self.target - value
        coarse = self.delta("coarse")
        if coarse is None:  # calibrate: one trial, then the opposite direction
            first = 1
            if self.buttons:
                first = _sign(rem)
            elif move is not None:  # again: same direction, away from a wrap
                first = move.sign
            for sign in (first, -first):
                if sign not in self.dead:
                    return self._commit(Move("coarse", sign), aimed=False)
            return Failure(UNCHANGED)
        k = math.trunc(rem / coarse)
        toward = _sign(rem / coarse)
        if (
            k == 0
            and move is not None
            and move.gear == "coarse"
            and self.counts["coarse"] == 1
            and not self.confirmed
            and abs(coarse) > WRAP_SUSPECT
            and toward == -move.sign
        ):  # a delta, or a wrap? measured once more before turning back
            self.confirmed = True
            return self._commit(Move("coarse", move.sign), aimed=False)
        if k:
            return self._commit(Move("coarse", toward, abs(k)), aimed=True)
        if self.fine:
            fine = self.delta("fine")
            if fine is None:  # a second length tried is already aimed
                return self._fine_move(toward, None, aimed=self.gear_size.tried > 1)
            k = math.trunc(rem / fine)
            return self._fine_move(_sign(rem / fine), max(abs(k), 1), aimed=True)
        return self._commit(Move("coarse", toward, 1), aimed=True)


@dataclass
class TextStepper(_Moves):
    """Text value (month names...): one move at a time until the shown value
    shows `display` (display_shown). A first move that changes nothing is tried
    the other way; the end of a list reverses the direction; coming back to a
    value already seen in this direction (a cyclic wheel went round) is a Round.
    On the fine gear, moving nothing in both directions tries a longer swipe
    first, and a second reversal a shorter one, which may have skipped the target.

    After a Round, `again` goes round once more only for a wording seen on the
    way. For another one, the fine gear makes one shorter swipe: a value the tour
    did not show proves that swipes skipped some, and the search goes on with that
    length; else the target is not there."""

    display: str = ""
    gear: Gear = "coarse"
    first_sign: int = 1
    max_actions: int = MAX_TEXT_ACTIONS
    last_value: str | None = None
    moved: bool = False
    sign: int = 0
    dead: set[int] = field(default_factory=set)
    seen: list[str] = field(default_factory=list)  # since the last reversal
    month: bool = False  # a month name, maybe inside a whole date
    tour: list[str] = field(default_factory=list)  # values of the last round
    probing: bool = False  # the last move was the shorter one after a Round

    def _key(self, norm: str) -> str:
        """What tells two values apart in `seen`: not the day, which may have been
        clamped on the way (December 31 → December 28), when months are looked for."""
        if self.month and not re.search(r"\d", self.display):
            return re.sub(r"\d+", "", norm)
        return norm

    def _not_found(self) -> Failure:
        return Failure(f"adjust failed: {self.display!r} not found")

    def step(self, value: str) -> Decision:
        norm = normalize(value)
        key = self._key(norm)
        if display_shown(self.display, value):
            return Done()
        if self.probing:
            self.probing = False
            if norm == self.last_value or key in self.tour:
                return self._not_found()  # nothing was skipped
            self.seen = []
            self.last_value = None  # a new search, with this length
        if self.last_move is not None and self.last_value is not None:
            if norm == self.last_value:
                if not self.moved:  # nothing ever changed: other way, then give up
                    self.dead.add(self.sign)
                    self.sign = 0
                else:  # end of a list: reverse
                    self.sign = -self.sign
                    self.reversals += 1
                    self.seen = []
                    if self.reversals > 1 and self.gear == "fine":
                        self.gear_size.resize(longer=False)
                    if self.reversals > MAX_REVERSALS:
                        return self._not_found()
            else:
                self.moved = True
                if key in self.seen[:-1]:  # went all the way round
                    self.last_value = norm
                    self.tour, self.seen = self.seen, [key]
                    return Round(self._not_found().reason)
        self.last_value = norm
        self.seen.append(key)
        return self._move()

    def again(self, display: str) -> Decision:
        """After a Round: go on with this wording (the same one or another)."""
        self.display = display
        if self.last_value is not None and display_shown(display, self.last_value):
            return Done()
        if not any(display_shown(display, value) for value in self.tour):
            if self.gear != "fine" or not self.gear_size.resize(longer=False):
                return self._not_found()
            self.probing = True
        return self._move()

    def _move(self) -> Decision:
        guard = self._guard()
        if guard is not None:
            return guard
        if self.sign == 0:
            stuck = len(self.dead) == 2 and self.gear == "fine"
            if stuck and self.gear_size.resize(longer=True):
                self.dead = set()
            choices = [
                s for s in (self.first_sign, -self.first_sign) if s not in self.dead
            ]
            if not choices:
                return Failure(UNCHANGED)
            self.sign = choices[0]
        self.actions += 1
        size = self.gear_size.size if self.gear == "fine" else None
        self.last_move = Move(self.gear, self.sign, size=size)
        return self.last_move
