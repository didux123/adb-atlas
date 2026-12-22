"""`adjust` steps (task 22), mixin of `Run`: set a wheel, picker or +/- stepper to
a goal variable without the AI.

The AI (or the stored recipe) only describes the control once: the node showing
the value, the wheel to swipe or the +/- buttons, the target template and part.
Atlas then serves plain `swipe` (direction + the wheel's bounds) or `tap`
Actions, one per observation, reading the value from each new dump: the first
action calibrates ("one swipe moves the value by how much?"), the next ones are
computed (adjust.NumericCalibrator / TextStepper). The caller's loop never sees
an `adjust` Action. The state lives in run memory, like a recipe cursor.

A value read right after a swipe may still move, and setting one control may
change another (a day clamped to its month): consecutive adjusts that served any
action are followed by one `wait`, then all read again from the first one, and
set again if needed (AdjustRun, MAX_PASSES). One that cannot reach its target is
put off once when others follow (day 31 while the month is February). Those done
or put off are kept until another goal step made the screen change (KeptAdjust): a
recipe that replaces this one, even after a submit without effect, starts with them.
One control may serve for two values (start / end tabs sharing the wheels): an adjust
kept before another step is not put back once an adjust was served after that step,
nor taken for corrected when its control is set again; a recipe that does not set it
itself is then served without being stored (_kept_lost). So is one that leaves out an
adjust that failed (_kept_failed): it would submit whatever the control shows.

Every failure (value unchanged both ways, oscillation, too many actions, value
unreadable, no display) is handed back to the AI with a hint, the recipe's policy
failing as for any recipe step.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from adb_atlas.adjust import (
    MAX_TEXT_ACTIONS,
    Decision,
    Done,
    Failure,
    FineGear,
    Move,
    NumericCalibrator,
    Revealer,
    Round,
    TextStepper,
    centred_bounds,
    date_part,
    display_shown,
    fine_size,
    has_word,
    normalize,
    read_number,
    value_node,
)
from adb_atlas.ai.schema import Navigator, NavigatorError
from adb_atlas.contract import Action, Target, VariableValue, printable
from adb_atlas.engine import serve
from adb_atlas.engine.adjust_refs import MAX_DISPLAY_LEN, resolve_ref, shown_text
from adb_atlas.engine.state import AdjustRun, ObsContext, Pending, Recipe, Source
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.recipe import AdjustSpec, RecipeStep
from adb_atlas.screen.parse import UiNode
from adb_atlas.templates import placeholders, render

# adjust steps that failed, could not be resolved, or ended their recipe without
# serving any action, in one next_step: beyond this, the run fails (an AI that
# keeps answering an adjust already done, or one that cannot be read, would
# otherwise recurse)
MAX_IDLE_ADJUSTS = 3
# times consecutive adjusts are read again (one wait each) before the next step
MAX_PASSES = 3
DISPLAY_RETRY = 'answer with the adjust action and its "display"'

_DIRECTIONS = {
    ("vertical", 1): "up",
    ("vertical", -1): "down",
    ("horizontal", 1): "left",
    ("horizontal", -1): "right",
}


def display_hint(spec: AdjustSpec) -> str:
    return f"adjust display for {spec.target_template} part {spec.part}"


def part_name(spec: AdjustSpec) -> str:
    return "value" if spec.part == "whole" else spec.part


def target_name(spec: AdjustSpec, rendered: str, target: int | None) -> str:
    """The target in words, for the AI: "month 11", or 'the month of "Dec 22 2001"'
    (the target's own text, never a Secret's)."""
    if target is not None:
        return f"{part_name(spec)} {target}"
    of = "" if spec.part == "whole" else " of"
    return f'the {part_name(spec)}{of} "{printable(rendered)}"'


def moved_nodes(spec: AdjustSpec, ctx: ObsContext) -> list[UiNode]:
    """The nodes an adjust acts on (wheel, or both buttons); [] when out of sight."""
    refs = [ref for ref in (spec.control, spec.inc, spec.dec) if ref is not None]
    nodes = [resolve_ref(ref, ctx.root) for ref in refs]
    return [n for n in nodes if n is not None] if None not in nodes else []


def adjusted_value(spec: AdjustSpec, ctx: ObsContext) -> UiNode | None:
    """The node whose text an adjust reads."""
    return value_node(
        resolve_ref(spec.value, ctx.root), resolve_ref(spec.control, ctx.root)
    )


def same_control(a: AdjustSpec, b: AdjustSpec, ctx: ObsContext) -> bool:
    """They move a same node, or read the same part of the same value (e.g. one
    through the wheel, the other through its container or its +/- buttons)."""
    moved = {id(n) for n in moved_nodes(a, ctx)}
    if not moved.isdisjoint(id(n) for n in moved_nodes(b, ctx)):
        return True
    value = adjusted_value(a, ctx)
    return a.part == b.part and value is not None and value is adjusted_value(b, ctx)


@dataclass
class AdjustState:
    """The adjust step being served: which one, and its decider."""

    recipe: Recipe
    pos: int
    step: RecipeStep
    kind: Literal["reveal", "numeric", "text"]
    decider: Revealer | NumericCalibrator | TextStepper
    label: str  # e.g. "year 2008→1997" (never a Secret: refused before)
    last_text: str
    target: int | None = None
    row: int | None = None  # run_step row of the last action served


@dataclass
class KeptAdjust:
    """An adjust done or put off on this screen, not submitted yet."""

    step: RecipeStep
    put_off: bool
    # its recipe did something else first (a tab to select, another field)
    led: bool = False
    crossed: bool = False  # another goal step changed this screen after it


class Adjusting:
    """Mixin of `Run`: serving an adjust step."""

    id: str
    _store: AtlasStore
    _nav: Navigator
    _steps: int
    _variables: dict[str, VariableValue]
    _recipe: Recipe | None
    _pending: Pending | None
    _last_row: int | None
    _history: list[str]
    _streak: int
    _need_resume: str | None
    _failed_pairs: set[tuple[int, int]]
    _adjust: AdjustState | None
    _adjust_idle: int
    # display of a text adjust (screen, template, part) → value, this run only
    _displays: dict[tuple[int, str, str], str | None]
    # what the value node showed to the AI that gave it ("": nothing readable)
    _display_saw: dict[tuple[int, str, str], str]
    # keys whose display was asked again after a whole round without it
    _display_retried: set[tuple[int, str, str]]
    # keys whose display was reached by moving the control, or checked
    _display_ok: set[tuple[int, str, str]]
    # (screen, part, normalized display) → target number it was accepted for
    _display_of: dict[tuple[int, str, str], int]
    _kept: dict[tuple[str, str], KeptAdjust]  # by (template, part)
    _kept_screen: int | None
    _kept_left: bool
    # crossed adjusts no longer kept, for this screen visit, and how many adjusts
    # of that key a recipe needs to be stored
    _kept_lost: dict[tuple[str, str], int]
    # adjusts that failed (or whose control was not found) in this screen visit
    _kept_failed: dict[tuple[str, str], RecipeStep]

    if TYPE_CHECKING:

        def _serve(
            self, ctx: ObsContext, fresh: serve.Fresh | None = None
        ) -> Action: ...
        def _decide(self, ctx: ObsContext, hint: str | None) -> Action: ...
        def _ask(
            self, ctx: ObsContext, hint: str | None, *, serve_only: bool = False
        ) -> Action: ...
        def _repair(self, ctx: ObsContext) -> Action: ...
        def _emit(
            self, action: Action, ctx: ObsContext | None = None, **kw: Any
        ) -> Action: ...
        def _terminal(
            self, status: Any, source: Any, reason: str, ctx: Any = None, **kw: Any
        ) -> Action: ...
        def _ask_missing(
            self, ctx: ObsContext, step: RecipeStep, name: str, source: Source
        ) -> Action: ...
        def _mark_served(self, recipe: Recipe) -> None: ...
        def _fail_policy(self, policy_id: int | None) -> None: ...
        def _redact(self, text: str) -> str: ...
        def _request(self, *args: Any) -> Any: ...
        def _apps_for_ai(self) -> tuple[list[str] | None, int]: ...
        def _log_ai_call(self, *args: Any) -> None: ...

    def _serve_adjust(
        self,
        ctx: ObsContext,
        recipe: Recipe,
        step: RecipeStep,
        source: Source,
        fresh: serve.Fresh | None,
    ) -> Action:
        spec = step.adjust
        assert spec is not None and ctx.screen is not None
        if self._adjust_idle >= MAX_IDLE_ADJUSTS:
            self._adjust = None
            self._recipe = None
            return self._terminal("failed", "atlas", "adjust: no progress", ctx)
        state = self._adjust
        if not (
            state is not None
            and state.recipe is recipe
            and state.pos == recipe.pos
            and state.step is step
            and state.row == self._last_row  # nothing else served since
        ):
            state = self._adjust = None
            self._leave_crossed(recipe)
        try:
            rendered = render(spec.target_template, self._variables)
        except KeyError as exc:  # a variable the caller did not give (task 17)
            return self._ask_missing(ctx, step, exc.args[0], source)
        if serve.references_secret(spec.target_template, self._variables):
            return self._adjust_failed(
                ctx, recipe, step, "adjust refused: the target is a secret variable"
            )
        value = resolve_ref(spec.value, ctx.root)
        control = resolve_ref(spec.control, ctx.root)
        inc = resolve_ref(spec.inc, ctx.root)
        dec = resolve_ref(spec.dec, ctx.root)
        buttons = spec.inc is not None and spec.dec is not None
        shown = value_node(value, control)
        if (buttons and (inc is None or dec is None)) or (
            not buttons and control is None
        ):
            self._adjust, self._adjust_idle = None, self._adjust_idle + 1
            self._give_up(recipe, step)
            return self._repair(ctx)  # "selector not found", as for any step
        if shown is not None and shown.password:
            return self._adjust_failed(
                ctx, recipe, step, "adjust refused: the value is a password field"
            )
        text = shown_text(shown)
        key = (recipe.screen_id, spec.target_template, spec.part)
        if (
            state is None
            or state.kind == "reveal"
            or (state.kind == "text" and self._guessed(key, text))
        ):
            moves = state.decider.actions if state is not None else 0
            built = self._start_adjust(
                ctx, recipe, step, rendered, text, control, moves
            )
            if isinstance(built, Failure):
                return self._adjust_failed(ctx, recipe, step, built.reason)
            state = self._adjust = built
        if text != state.last_text:  # the value moved: progress, not a loop
            self._streak = 1
            state.last_text = text
        if state.kind == "numeric":
            current = read_number(text, spec.part)
            if current is None:
                return self._adjust_failed(
                    ctx, recipe, step, "adjust failed: value not readable"
                )
            assert isinstance(state.decider, NumericCalibrator)
            decision = state.decider.step(current)
        elif isinstance(state.decider, TextStepper):
            decision = state.decider.step(text)
            if isinstance(decision, Round):
                decision = self._display_again(
                    ctx, key, spec, rendered, text, state, decision
                )
        else:
            assert isinstance(state.decider, Revealer)
            decision = state.decider.step()
        if isinstance(decision, Failure):
            following = recipe.steps[recipe.pos + 1 : recipe.pos + 2]
            # every value was shown: the next adjusts would not bring it
            rounded = isinstance(state.decider, TextStepper) and state.decider.tour
            if (
                following
                and not rounded
                and following[0].type == "adjust"
                and recipe.pos not in recipe.adjusts.deferred
            ):
                return self._adjust_deferred(ctx, recipe, step, decision, fresh)
            return self._adjust_failed(ctx, recipe, step, decision.reason)
        if isinstance(decision, Done):
            return self._adjust_done(ctx, recipe, state, fresh)
        return self._adjust_move(ctx, recipe, state, decision, source, control)

    def _start_adjust(
        self,
        ctx: ObsContext,
        recipe: Recipe,
        step: RecipeStep,
        rendered: str,
        text: str,
        control: UiNode | None,
        moves: int,
    ) -> AdjustState | Failure:
        """Numeric when both the target part and the shown value are numbers;
        text (the AI's display of the target for this run) when the target is
        not a number or a month is shown as a word; else the value is not
        readable (a placeholder): one move to reveal it (`moves`: already made),
        then the same choice again."""
        spec = step.adjust
        assert spec is not None
        buttons = spec.inc is not None and spec.dec is not None
        fine = not buttons and control is not None
        gear = FineGear(fine_size(control, spec.orientation)) if fine else FineGear()
        name = part_name(spec)
        key = (recipe.screen_id, spec.target_template, spec.part)
        target = date_part(rendered, spec.part)
        current = read_number(text, spec.part)
        if target is None and (
            spec.part not in ("whole", "month")
            or (spec.part == "month" and current is not None and not has_word(rendered))
        ):
            # a number to set but the variable has no such part: never a text
            # search over a numeric wheel
            return Failure(
                f"adjust failed: no {spec.part} in {spec.target_template} "
                "(dates: dd/mm/yyyy, yyyy-mm-dd, dd-mm-yyyy, dd.mm.yyyy, hh:mm, or "
                "the month as a word with the day and the 4-digit year)"
            )
        if target is not None and current is not None:
            calibrator = NumericCalibrator(
                target=target,
                fine=fine,
                buttons=buttons,
                gear_size=gear,
                actions=moves,
            )
            return AdjustState(
                recipe,
                recipe.pos,
                step,
                "numeric",
                calibrator,
                f"{name} {current}→{target}",
                text,
            )
        worded = text and (
            target is None
            or (spec.part == "month" and has_word(text))
            or (
                spec.part == "whole"
                and (self._displays.get(key) or (moves and spec.display))
            )
        )
        if not worded:
            if moves:
                return Failure("adjust failed: value not readable even after a move")
            goal = target if target is not None else spec.target_template
            return AdjustState(
                recipe, recipe.pos, step, "reveal", Revealer(), f"{name} ?→{goal}", text
            )
        display = self._adjust_display(ctx, key, spec, rendered, text, target)
        if display is None:
            return Failure(f"adjust failed: no display for {display_hint(spec)}")
        stepper = TextStepper(
            display=display,
            gear="fine" if fine else "coarse",
            gear_size=gear,
            actions=moves,
            month=spec.part == "month",
        )
        return AdjustState(
            recipe,
            recipe.pos,
            step,
            "text",
            stepper,
            f"{name} {text}→{display}",
            text,
            target,
        )

    def _adjust_move(
        self,
        ctx: ObsContext,
        recipe: Recipe,
        state: AdjustState,
        move: Move,
        source: Source,
        control: Any,
    ) -> Action:
        """Serve one swipe (wheel) or tap (+/- button), recorded and pending."""
        spec = state.step.adjust
        assert spec is not None and ctx.screen is not None
        size = ctx.obs.screen_size
        if spec.inc is not None and spec.dec is not None:
            ref = spec.inc if move.sign > 0 else spec.dec
            node = resolve_ref(ref, ctx.root)
            assert node is not None  # checked by _serve_adjust
            verb, direction = "tap", None
            target = serve.node_target(node, ref.selector, size)
        else:
            assert spec.control is not None and control is not None
            bounds = control.bounds
            if move.size is not None:
                bounds = centred_bounds(bounds, spec.orientation, move.size)
            verb, direction = "swipe", _DIRECTIONS[(spec.orientation, move.sign)]
            x1, y1, x2, y2 = bounds
            w, h = max(size[0], 1), max(size[1], 1)
            rel = (
                min(max((x1 + x2) / 2 / w, 0.0), 1.0),
                min(max((y1 + y2) / 2 / h, 0.0), 1.0),
            )
            target = Target(
                selector=spec.control.selector, bounds=bounds, rel_point=rel
            )
        done = state.decider.actions
        if move.planned:
            total = str(done - 1 + move.planned)
        else:
            total = str(MAX_TEXT_ACTIONS) if state.kind == "text" else "?"
        action = Action(
            type=verb,
            target=target,
            direction=direction,
            source=source,
            screen_id=ctx.screen_id,
            confidence=serve.LOW_CONFIDENCE
            if ctx.fp.sparse
            else serve.CONFIDENCE[source],
            reason=f"{ctx.screen.name} — adjust {state.label}: {verb} {done}/{total}",
        )
        self._emit(
            action, ctx, policy_id=recipe.policy_id, pos=recipe.pos, step=state.step
        )
        assert self._last_row is not None
        state.row = self._last_row
        recipe.adjusts.moves += 1
        recipe.adjusts.total += 1
        self._pending = Pending(
            state.step,
            recipe.policy_id,
            recipe.scope,
            self._last_row,
            ctx.screen.id,
            ctx.ident,
            ctx.state,
            ctx.fields,
        )
        return action

    def _adjust_done(
        self,
        ctx: ObsContext,
        recipe: Recipe,
        state: AdjustState,
        fresh: serve.Fresh | None,
    ) -> Action:
        """The value is reached: on to the next adjust, or the end of the run."""
        self._adjust = None
        count = state.decider.actions
        spec = state.step.adjust
        if isinstance(state.decider, TextStepper) and spec is not None:
            key = (recipe.screen_id, spec.target_template, spec.part)
            self._display_ok.add(key)  # read again later: never checked twice
            if state.target is not None and spec.part == "month":
                shown = normalize(state.decider.display)
                self._display_of[(recipe.screen_id, spec.part, shown)] = state.target
        self._keep(ctx, recipe, state.step, put_off=False)
        if count or not recipe.adjusts.passes:  # silent when only read again
            self._note(ctx, state.step, f"{state.label} reached in {count} actions")
        return self._next_adjust(ctx, recipe, fresh)

    def _adjust_deferred(
        self,
        ctx: ObsContext,
        recipe: Recipe,
        step: RecipeStep,
        failure: Failure,
        fresh: serve.Fresh | None,
    ) -> Action:
        """Out of reach for now: the adjusts that follow may make it possible."""
        self._adjust = None
        recipe.adjusts.deferred.add(recipe.pos)
        recipe.adjusts.retry = True
        self._keep(ctx, recipe, step, put_off=True)
        assert step.adjust is not None
        name = part_name(step.adjust)
        self._note(ctx, step, f"{name}: put off, not set ({failure.reason})")
        return self._next_adjust(ctx, recipe, fresh)

    def _next_adjust(
        self, ctx: ObsContext, recipe: Recipe, fresh: serve.Fresh | None
    ) -> Action:
        """After an adjust. At the end of consecutive ones that moved anything,
        wait then read them all again; otherwise the recipe goes on (next step,
        or its end)."""
        assert ctx.screen is not None
        step = recipe.steps[recipe.pos]
        recipe.pos += 1
        self._mark_served(recipe)
        ended = recipe.pos >= len(recipe.steps)
        if not ended and recipe.steps[recipe.pos].type == "adjust":
            return self._serve(ctx, fresh)
        run = recipe.adjusts
        if run.moves or run.retry:
            if run.passes >= MAX_PASSES:
                return self._adjust_failed(
                    ctx,
                    recipe,
                    step,
                    "adjust failed: the values do not hold once they are set",
                    keep=True,
                )
            run.passes += 1
            run.moves, run.retry = 0, False
            while recipe.pos and recipe.steps[recipe.pos - 1].type == "adjust":
                recipe.pos -= 1
            return self._emit(
                Action(
                    type="wait",
                    source="atlas",
                    screen_id=ctx.screen.id,
                    reason=f"{ctx.screen.name} — adjust: wait, then check the values",
                ),
                ctx,
            )
        recipe.adjusts = AdjustRun()
        if not ended:
            return self._serve(ctx, fresh)
        if not run.total:  # the recipe ends without any action: may ask the AI again
            self._adjust_idle += 1
        if run.passes:  # the waits were no loop
            self._streak = 1
        return self._decide(ctx, None)  # recipe end: extend, verify goal...

    def _adjust_failed(
        self,
        ctx: ObsContext,
        recipe: Recipe,
        step: RecipeStep,
        reason: str,
        *,
        keep: bool = False,
    ) -> Action:
        """Hand back to the AI with the reason as hint; the policy fails as for
        any recipe step that did not work (never replayed here in this run)."""
        spec = step.adjust
        assert spec is not None
        key = (recipe.screen_id, spec.target_template, spec.part)
        self._displays.pop(key, None)  # maybe the display was wrong: asked again
        self._display_ok.discard(key)
        self._display_retried.discard(key)
        if not keep:  # the AI decides again on this one
            self._give_up(recipe, step)
        reason = f"{reason} ({part_name(spec)} of {spec.target_template})"
        for kept in self._kept.values():
            if kept.put_off and kept.step.adjust is not None:
                reason += f"; {part_name(kept.step.adjust)}: put off, not set"
        reason = self._redact(reason)
        self._adjust = None
        self._adjust_idle += 1
        self._recipe = None
        if recipe.policy_id is not None:
            self._failed_pairs.add((recipe.policy_id, recipe.screen_id))
        self._fail_policy(recipe.policy_id)
        self._note(ctx, step, reason)
        if self._adjust_idle >= MAX_IDLE_ADJUSTS:
            return self._terminal("failed", "atlas", reason, ctx)
        return self._ask(ctx, reason)

    def _note(self, ctx: ObsContext, step: RecipeStep, text: str) -> None:
        assert step.adjust is not None
        name = ctx.screen.name if ctx.screen is not None else "?"
        note = f"{name}: adjust {step.adjust.target_template} {text}"
        self._history.append(self._redact(note))
        self._history = self._history[-10:]

    # ---- adjusts kept for the screen visit ---------------------------------------------

    def _keep(
        self, ctx: ObsContext, recipe: Recipe, step: RecipeStep, *, put_off: bool
    ) -> None:
        assert step.adjust is not None
        self._visit_kept(recipe)
        key = (step.adjust.target_template, step.adjust.part)
        old = self._kept.get(key)
        led = any(s.adjust is None for s in recipe.steps[: recipe.pos])
        led = led or (old is not None and old.step is step and old.led)
        self._drop_same_control(ctx, [step])
        self._kept[key] = KeptAdjust(step, put_off, led)
        if not put_off:
            done = recipe.steps[: recipe.pos + 1]
            for key, failed in list(self._kept_failed.items()):
                if self._sets(ctx, done, failed):
                    del self._kept_failed[key]

    def _visit_kept(self, recipe: Recipe) -> None:
        if self._kept_screen != recipe.screen_id:
            self._forget_kept()
            self._kept_screen = recipe.screen_id
        self._kept_left = False

    def _forget_kept(self) -> None:
        self._kept.clear()
        self._kept_lost.clear()
        self._kept_failed.clear()

    def _give_up(self, recipe: Recipe, step: RecipeStep) -> None:
        """An adjust that failed: the AI decides again on this one."""
        assert step.adjust is not None
        self._visit_kept(recipe)
        key = (step.adjust.target_template, step.adjust.part)
        self._kept.pop(key, None)
        self._kept_failed[key] = step

    @staticmethod
    def _sets(ctx: ObsContext, steps: list[RecipeStep], failed: RecipeStep) -> bool:
        """`steps` do what a failed adjust had to: the same part of the variable, the
        same control before any other step (corrected mapping; later, it may be
        another tab's), or its variable used otherwise (typed)."""
        spec = failed.adjust
        assert spec is not None
        names = serve.recipe_variables([failed])
        other = False
        for step in steps:
            if step.adjust is None:
                other = True
                if not names.isdisjoint(serve.recipe_variables([step])):
                    return True
            elif (step.adjust.target_template, step.adjust.part) == (
                spec.target_template,
                spec.part,
            ) or (not other and same_control(spec, step.adjust, ctx)):
                return True
        return False

    def _cross_kept(self) -> None:
        """Another goal step changed the screen of the kept adjusts: it may have
        changed what their controls act on (a tab, a selected field)."""
        for kept in self._kept.values():
            kept.crossed = True

    def _leave_crossed(self, recipe: Recipe) -> None:
        """An adjust is served after another step: the adjusts kept before that
        step may belong to another tab or field, where setting them again now
        would change the wrong value. Not put back any more, unless the recipe
        still sets them; remembered as lost."""
        before, ahead = recipe.steps[: recipe.pos], recipe.steps[recipe.pos :]
        keys = {(s.adjust.target_template, s.adjust.part) for s in ahead if s.adjust}
        for key, kept in list(self._kept.items()):
            # this recipe sets the same value twice (e.g. in both tabs)
            twice = key in keys and any(s is kept.step for s in before)
            if kept.crossed and (twice or key not in keys):
                del self._kept[key]
                needed = 2 if twice else 1
                self._kept_lost[key] = max(self._kept_lost.get(key, 0), needed)

    def _drop_same_control(self, ctx: ObsContext, steps: list[RecipeStep]) -> None:
        """Forget the kept adjusts of a control that `steps` set: the last
        mapping wins (two of them would undo each other). When `steps` do something
        else first, or did (crossed), it may have set another value with this
        control: remembered as lost."""
        for key, kept in list(self._kept.items()):
            old = kept.step.adjust
            first = next(
                (
                    i
                    for i, s in enumerate(steps)
                    if old and s.adjust and same_control(old, s.adjust, ctx)
                ),
                None,
            )
            if first is None:
                continue
            del self._kept[key]
            if kept.crossed or any(s.adjust is None for s in steps[:first]):
                self._kept_lost.setdefault(key, 1)

    def _kept_adjusts(
        self, ctx: ObsContext, screen_id: int, steps: list[RecipeStep]
    ) -> tuple[list[RecipeStep], bool]:
        """The kept adjusts a recipe starting on this screen does not repeat, and
        whether the recipe still lacks some: their control is out of sight, may act
        on something else since another step (lost), needs a step it does not have
        (led), or they failed."""
        if self._kept_screen != screen_id:
            self._forget_kept()
        for key, kept in list(self._kept.items()):
            if kept.crossed:
                del self._kept[key]
                self._kept_lost.setdefault(key, 1)
        failed = any(not self._sets(ctx, steps, f) for f in self._kept_failed.values())
        self._drop_same_control(ctx, steps)
        given = Counter(
            (s.adjust.target_template, s.adjust.part) for s in steps if s.adjust
        )
        missing = [
            kept.step
            for key, kept in self._kept.items()
            if key not in given and kept.step.adjust is not None
        ]
        shown = [s for s in missing if s.adjust and moved_nodes(s.adjust, ctx)]
        given.update(
            (s.adjust.target_template, s.adjust.part) for s in shown if s.adjust
        )
        lost = any(given[key] < needed for key, needed in self._kept_lost.items())
        led = any(kept.led and kept.step in shown for kept in self._kept.values())
        return shown, lost or failed or led or len(shown) < len(missing)

    def _leave_kept(self, ctx: ObsContext) -> None:
        """Once another goal step led to a screen that is no obstacle, the kept
        adjusts were submitted: coming back to their screen starts afresh."""
        if ctx.screen is None:  # not known yet (loading)
            return
        if ctx.screen.id == self._kept_screen:
            self._kept_left = False
        elif self._kept_left and not ctx.screen.is_obstacle:
            self._forget_kept()

    # ---- display (text values) ---------------------------------------------------------

    def _adjust_display(
        self,
        ctx: ObsContext,
        key: tuple[int, str, str],
        spec: AdjustSpec,
        rendered: str,
        text: str,
        target: int | None,
    ) -> str | None:
        """How the target appears on this control, for this run: given with the
        AI's answer (never stored), else asked once per run and adjust step.

        One that matches what is shown before the control was moved to it may just
        be copied from the screen, and one already accepted for another number is
        contradictory (months only): checked by one more AI call. Any other one
        given before the control showed a value is a guess ("Dec" where it writes
        "December"): asked again before the first move, with the value quoted."""
        if spec.display:  # used once: a checked or corrected one replaces it
            given, spec.display = spec.display, None
            if normalize(given) != normalize(self._displays.get(key) or ""):
                self._display_ok.discard(key)
                self._display_retried.discard(key)
            self._displays[key] = given
            self._display_saw[key] = spec.display_saw
        name, label = (
            self._redact(target_name(spec, rendered, target)),
            self._redact(text),
        )
        if key not in self._displays:
            hint = (
                f'{display_hint(spec)}: the control shows "{label}" now; give in '
                f'"display" the wording of the TARGET, {name}, as this control '
                "would write it, not of the value shown now"
            )
            self._displays[key] = self._ask_display(ctx, hint)
            self._display_saw[key] = text
        display = self._displays[key]
        if display is None or key in self._display_ok:
            return display
        if display_shown(display, text) or self._contradictory(key, display, target):
            check = (
                f"adjust display check for {spec.target_template} part {spec.part}: "
                f'you gave "{self._redact(display)}" and the control shows "{label}" '
                f"now: is that {name}? If it is, answer the adjust with the same "
                f'"display"; if not, with the wording of {name} on this control'
            )
        elif self._guessed(key, text):
            check = (
                f'{display_hint(spec)}: you gave "{self._redact(display)}" before the '
                f'control showed any value; it shows "{label}" now; give in "display" '
                f"the wording of the TARGET, {name}, exactly as this control writes "
                f"it: the one shown now only if it is already {name}"
            )
        else:
            return display
        display = self._ask_display(ctx, check)
        if display is not None and self._contradictory(key, display, target):
            display = None
        self._displays[key], self._display_saw[key] = display, text
        self._display_ok.add(key)
        return display

    def _contradictory(
        self, key: tuple[int, str, str], display: str, target: int | None
    ) -> bool:
        known = self._display_of.get((key[0], key[2], normalize(display)))
        return target is not None and known is not None and known != target

    def _guessed(self, key: tuple[int, str, str], text: str) -> bool:
        """The display in use was given before the control showed how it writes a
        value: nothing readable then, or a text without any number (a placeholder
        that is not declared as one) where there are some now."""
        if not text or key in self._display_ok or not self._displays.get(key):
            return False
        saw = self._display_saw.get(key, "")
        return not saw or (
            any(ch.isdigit() for ch in text) and not any(ch.isdigit() for ch in saw)
        )

    def _display_again(
        self,
        ctx: ObsContext,
        key: tuple[int, str, str],
        spec: AdjustSpec,
        rendered: str,
        text: str,
        state: AdjustState,
        failure: Failure,
    ) -> Decision:
        """The control went all the way round without the display: the wording is
        asked again, once per adjust, before any other move."""
        assert isinstance(state.decider, TextStepper)
        display = state.decider.display
        if key not in self._display_retried:
            self._display_retried.add(key)
            name = self._redact(target_name(spec, rendered, state.target))
            hint = (
                f'{display_hint(spec)}: "{self._redact(display)}" was not found '
                "although the control showed all its values; it shows "
                f'"{self._redact(text)}" now; give in "display" the wording of the '
                f"TARGET, {name}, exactly as this control writes it: the one shown "
                f"now only if it is already {name}"
            )
            answer = self._ask_display(ctx, hint)
            if answer is None or self._contradictory(key, answer, state.target):
                return Failure(failure.reason)
            display = answer
            self._displays[key], self._display_saw[key] = display, text
            self._display_ok.add(key)
            state.label = f"{part_name(spec)} {text}→{display}"
        return state.decider.again(display)

    def _forget_adjusted(self, names: set[str]) -> None:
        """The value of these variables changes: how it was shown is stale, and
        the adjusts done with it are no longer done."""

        def stale(template: str) -> bool:
            return not names.isdisjoint(placeholders(template))

        self._displays = {k: v for k, v in self._displays.items() if not stale(k[1])}
        self._display_ok = {k for k in self._display_ok if not stale(k[1])}
        self._display_retried = {k for k in self._display_retried if not stale(k[1])}
        self._kept = {k: v for k, v in self._kept.items() if not stale(k[0])}
        for step in self._recipe.steps if self._recipe is not None else ():
            if step.adjust is not None and stale(step.adjust.target_template):
                step.adjust.display = None

    def _ask_display(self, ctx: ObsContext, asked: str) -> str | None:
        """One AI call (one retry) whose only use is the adjust's `display`;
        its other actions are ignored (the stored recipe goes on)."""
        hint = asked
        apps = self._apps_for_ai()
        for _ in range(2):
            req = self._request(ctx, hint, apps, None)
            step_idx, started = self._steps, time.monotonic()
            if hasattr(self._nav, "last_call"):  # never log a previous call's trace
                try:
                    self._nav.last_call = None  # type: ignore[attr-defined]
                except AttributeError:
                    pass
            try:
                resp = self._nav.decide(req)
            except NavigatorError as exc:
                self._log_ai_call(req, None, "error", str(exc), step_idx, started)
                return None
            display = next(
                (
                    printable(a.display).strip()
                    for a in resp.actions
                    if a.type == "adjust" and a.display and printable(a.display).strip()
                ),
                None,
            )
            if display is not None and len(display) <= MAX_DISPLAY_LEN:
                self._log_ai_call(req, resp, "ok", None, step_idx, started)
                return display
            self._log_ai_call(
                req, resp, "invalid", "no adjust display", step_idx, started
            )
            hint = serve.join_hints(asked, DISPLAY_RETRY)
        return None
