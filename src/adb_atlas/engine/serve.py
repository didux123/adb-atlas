"""Pure helpers of the run engine: variables, targets, masking, recipes, thumbnails."""

from __future__ import annotations

import io
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from PIL import Image

from adb_atlas.ai.schema import AiAction, NavigatorResponse, VariableInfo
from adb_atlas.contract import (
    Action,
    File,
    Observation,
    Secret,
    Selector,
    Target,
    VariableValue,
    printable,
)
from adb_atlas.engine.state import ObsContext, Source
from adb_atlas.knowledge.store import PolicyRecord
from adb_atlas.recipe import AdjustSpec, NodeRef, RecipeStep
from adb_atlas.screen.fingerprint import Fingerprint, compute_fingerprint
from adb_atlas.screen.parse import UiNode, compact_elements, iter_nodes
from adb_atlas.screen.selector import (
    build_selector,
    resolve_selector,
    structural_path,
)
from adb_atlas.templates import render

MASK = "***"
THUMBNAIL_MAX = 360
CONFIDENCE = {"atlas": 1.0, "ai": 0.8}
LOW_CONFIDENCE = 0.5  # sparse screens and coordinate-only targets
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


# ---- variables -------------------------------------------------------------------


def variable_infos(variables: Mapping[str, VariableValue]) -> list[VariableInfo]:
    """What the AI may know of the variables: never a secret's value."""
    infos: list[VariableInfo] = []
    for name, value in variables.items():
        if isinstance(value, Secret):
            infos.append(VariableInfo(name=name, kind="secret"))
        elif isinstance(value, File):
            label = os.path.basename(value.path)
            if value.mime:
                label = f"{label} ({value.mime})"
            infos.append(VariableInfo(name=name, kind="file", value=label))
        else:
            infos.append(VariableInfo(name=name, kind="text", value=value))
    return infos


def mask_variables(variables: Mapping[str, VariableValue]) -> dict[str, Any]:
    """Variables as stored in `runs`: secrets masked, files reduced to their name."""
    out: dict[str, Any] = {}
    for name, value in variables.items():
        if isinstance(value, Secret):
            out[name] = MASK
        elif isinstance(value, File):
            out[name] = {"file": os.path.basename(value.path)}
        else:
            out[name] = value
    return out


def references_secret(
    template: str | None, variables: Mapping[str, VariableValue]
) -> bool:
    if not template:
        return False
    return any(
        isinstance(variables.get(name), Secret)
        for name in _PLACEHOLDER.findall(template)
    )


def masked_action(
    action: Action, step: RecipeStep | None, variables: Mapping[str, VariableValue]
) -> dict[str, Any]:
    """JSON of an action for `run_steps`: typed text hidden when it holds a secret,
    local file path reduced to its name (as in `runs.variables`), secret values
    an AI may echo (reason, impossible reason, error text) masked."""
    data = action.model_dump(mode="json")
    if data.get("file_path"):
        data["file_path"] = os.path.basename(data["file_path"])
    if step is not None and references_secret(step.text_template, variables):
        data["text"] = MASK
    redact = secret_redactor(variables)
    if redact is not None:
        for key in ("reason", "text"):
            if data.get(key):
                data[key] = redact(data[key])
        _redact_missing(data.get("missing"), redact)
        target = data.get("target") or {}
        _redact_selector(target.get("selector"), redact)
    return data


def _redact_selector(
    selector: dict[str, Any] | None, redact: Callable[[str], str]
) -> None:
    """Screen texts kept in a selector: a Secret the run no longer holds (a
    regenerated password still shown in a field) is not templatized, so masked."""
    if not selector:
        return
    for key in ("text", "content_desc"):
        if selector.get(key):
            selector[key] = redact(selector[key])


def _redact_missing(
    missing: dict[str, Any] | None, redact: Callable[[str], str]
) -> None:
    """An AI-written input request: description and choice options masked."""
    if not missing:
        return
    if missing.get("description"):
        missing["description"] = redact(missing["description"])
    if missing.get("options"):
        missing["options"] = [redact(o) for o in missing["options"]]


def redact_step(step: RecipeStep, variables: Mapping[str, VariableValue]) -> RecipeStep:
    """A recipe step as stored: AI-written labels (field_role, input request
    description and options) with secret values masked."""
    redact = secret_redactor(variables)
    if redact is None:
        return step
    data = step.model_dump(mode="json")
    if data.get("field_role"):
        data["field_role"] = redact(data["field_role"])
    _redact_missing(data.get("missing"), redact)
    _redact_missing(data.get("need"), redact)
    for selector in data.get("selectors") or []:
        _redact_selector(selector, redact)
    return RecipeStep.model_validate(data)


def secret_redactor(
    variables: Mapping[str, VariableValue],
) -> Callable[[str], str] | None:
    """Replace Secret values (whole token, case-insensitive, len >= 2) by `***`,
    also in their JSON-escaped forms (a raw LLM answer, a JSON dump).

    Known limitation: the screenshot pixels may still show a typed secret.
    """
    forms: set[str] = set()
    for v in variables.values():
        if isinstance(v, Secret):
            raw = v.reveal()
            forms |= {
                raw,
                json.dumps(raw)[1:-1],
                json.dumps(raw, ensure_ascii=False)[1:-1],
            }
    values = sorted(forms, key=len, reverse=True)
    values = [v for v in values if len(v) >= 2]
    if not values:
        return None
    alts = "|".join(re.escape(v) for v in values)
    pattern = re.compile(rf"(?<!\w)(?:{alts})(?!\w)", re.IGNORECASE)
    return lambda value: pattern.sub(MASK, value)


def elements(root: UiNode, variables: Mapping[str, VariableValue]) -> list[str]:
    """Compact element lines for the AI and the atlas, secrets redacted."""
    return compact_elements(root, secret_redactor(variables))


def recipe_variables(steps: list[RecipeStep]) -> set[str]:
    """Variables a recipe needs: typed text, templated selectors, pushed file."""
    names: set[str] = set()
    for step in steps:
        values = [step.text_template]
        for sel in step.selectors:
            values += [sel.text, sel.content_desc]
        for value in values:
            if value:
                names.update(_PLACEHOLDER.findall(value))
        if step.file_var:
            names.add(step.file_var)
        if step.adjust is not None:
            names.update(_PLACEHOLDER.findall(step.adjust.target_template))
    return names


# ---- replay ----------------------------------------------------------------------


# a global obstacle recipe only dismisses (task 19): these step types, at most
# MAX_DISMISS_STEPS of them; anything else is a goal action (never global)
DISMISS_TYPES = frozenset({"tap", "long_press", "back", "wait"})
MAX_DISMISS_STEPS = 2


def dismissal_only(steps: Sequence[RecipeStep]) -> bool:
    """A recipe fit for a global obstacle: 1-2 tap/long_press/back/wait steps."""
    return 0 < len(steps) <= MAX_DISMISS_STEPS and all(
        step.type in DISMISS_TYPES for step in steps
    )


def proven(policy: PolicyRecord) -> bool:
    """Spec §5.4: more successes than recent (consecutive) failures."""
    return policy.success > policy.consecutive_failures


def join_hints(first: str | None, second: str) -> str:
    return f"{first}; {second}" if first else second


# ---- targets ---------------------------------------------------------------------


def node_target(
    node: UiNode, selector: Selector | None, screen_size: tuple[int, int]
) -> Target:
    x1, y1, x2, y2 = node.bounds
    width, height = max(screen_size[0], 1), max(screen_size[1], 1)
    rel = (
        min(max((x1 + x2) / 2 / width, 0.0), 1.0),
        min(max((y1 + y2) / 2 / height, 0.0), 1.0),
    )
    return Target(selector=selector, bounds=node.bounds, rel_point=rel)


def resolve_first(
    selectors: list[Selector],
    ctx: ObsContext,
    variables: Mapping[str, VariableValue],
) -> tuple[Selector, UiNode] | None:
    for sel in selectors:
        node = resolve_selector(sel, ctx.root, variables, ctx.obs.locale)
        if node is not None:
            return sel, node
    return None


def file_problem(
    step: RecipeStep, variables: Mapping[str, VariableValue], source: Source
) -> tuple[str, bool] | None:
    """For push_file without a File variable: (reason, penalise the policy).

    A missing variable is the caller's problem: no penalty. A variable of another
    kind in a replayed recipe means the stored recipe does not fit the caller's
    variables: penalised. A fresh AI step (not tried yet) is never penalised.
    """
    if step.type != "push_file":
        return None
    name = step.file_var
    if not name:  # corrupt step: only a replayed recipe can be blamed
        return "push_file: no file variable", source == "atlas"
    value = variables.get(name)
    if isinstance(value, File):
        return None
    if value is None:
        return f"push_file: unknown variable {name}", False
    return f"push_file: variable {name} is not a File", source == "atlas"


def step_action(
    step: RecipeStep,
    target: Target | None,
    ctx: ObsContext,
    variables: Mapping[str, VariableValue],
    source: Source,
    reason: str,
) -> Action:
    """The Action for a recipe step. Raises KeyError for an unknown variable."""
    text = render(step.text_template, variables) if step.text_template else None
    file_value = variables.get(step.file_var) if step.file_var else None
    low = ctx.fp.sparse or (target is not None and target.bounds is None)
    return Action(
        type=step.type,
        target=target,
        text=text,
        package=step.package,
        direction=step.direction,
        file_var=step.file_var,
        file_path=file_value.path if isinstance(file_value, File) else None,
        missing=step.missing,
        cold=step.cold,
        source=source,
        screen_id=ctx.screen_id,
        confidence=LOW_CONFIDENCE if low else CONFIDENCE[source],
        reason=reason,
    )


# ---- recipes ---------------------------------------------------------------------


def to_recipe_step(
    action: AiAction,
    node: UiNode | None,
    variables: Mapping[str, VariableValue],
    locale: str | None,
) -> RecipeStep:
    return RecipeStep(
        type=action.type,
        selectors=[build_selector(node, variables, locale)] if node else [],
        rel_point=None if node else action.rel_point,
        text_template=action.text_template,
        direction=action.direction,
        package=action.package,
        file_var=action.file_var,
        missing=action.missing,
        field_role=action.field_role,
    )


Fresh = dict[int, tuple[UiNode, Selector]]
"""Nodes the AI just designated, by recipe position, with the selector built for each."""


def convert_response(
    resp: NavigatorResponse,
    ctx: ObsContext,
    variables: Mapping[str, VariableValue],
) -> str | tuple[list[RecipeStep], Fresh]:
    """AI actions → recipe steps (+ designated nodes by position), or an error hint."""
    if not resp.actions:
        return "no action"
    steps: list[RecipeStep] = []
    fresh: Fresh = {}
    for pos, action in enumerate(resp.actions):
        if action.type == "adjust":
            adjusted = adjust_step(action, ctx, variables)
            if isinstance(adjusted, str):
                return adjusted
            steps.append(adjusted)
            continue
        node = None
        if action.element_index is not None:
            node = ctx.node(action.element_index)
            if node is None:
                return "invalid element index"
        step = to_recipe_step(action, node, variables, ctx.obs.locale)
        if node is not None:
            fresh[pos] = (node, step.selectors[0])
        steps.append(step)
    steps = cap_swipes(steps)  # task 21: the AI re-observes after 3 swipes
    fresh = {pos: f for pos, f in fresh.items() if pos < len(steps)}
    return steps, fresh


# ---- adjust (task 22) --------------------------------------------------------------

MAX_DISPLAY_LEN = 100


def node_ref(
    node: UiNode,
    root: UiNode,
    variables: Mapping[str, VariableValue],
    locale: str | None,
) -> NodeRef:
    """An adjust node: its selector without text/description (a wheel's text is
    its value) and its rank among the nodes that selector matches here."""
    selector = build_selector(node, variables, locale).model_copy(
        update={"text": None, "content_desc": None}
    )
    matches = ref_matches(selector, root)
    rank = next((i for i, n in enumerate(matches) if n is node), 0)
    return NodeRef(selector=selector, rank=rank)


def ref_matches(selector: Selector, root: UiNode) -> list[UiNode]:
    """Nodes with the selector's resource id, structural path and class."""
    return [
        n
        for n in iter_nodes(root)
        if (not selector.resource_id or n.resource_id == selector.resource_id)
        and (
            not selector.structural_path
            or structural_path(n) == selector.structural_path
        )
        and (not selector.class_name or n.class_name == selector.class_name)
    ]


def resolve_ref(ref: NodeRef | None, root: UiNode) -> UiNode | None:
    if ref is None:
        return None
    matches = ref_matches(ref.selector, root)
    return matches[ref.rank] if ref.rank < len(matches) else None


def adjust_error(
    action: AiAction, variables: Mapping[str, VariableValue]
) -> str | None:
    """Why an AI adjust target is refused: it must reference goal variables
    only, none of them a Secret (its value could not be read or compared
    without exposing it)."""
    template = action.target_template or ""
    names = _PLACEHOLDER.findall(template)
    if not names or any(name not in variables for name in names):
        return (
            "adjust: target_template must reference a goal variable, e.g. "
            "{birthday} (never a literal value)"
        )
    if references_secret(template, variables):
        return "adjust: target_template must not reference a secret variable"
    if action.display is not None and (
        not printable(action.display).strip() or len(action.display) > MAX_DISPLAY_LEN
    ):
        return f"adjust: display must be 1-{MAX_DISPLAY_LEN} printable characters"
    return None


def adjust_step(
    action: AiAction, ctx: ObsContext, variables: Mapping[str, VariableValue]
) -> RecipeStep | str:
    """An AI adjust action → its recipe step, or an error hint."""
    error = adjust_error(action, variables)
    if error is not None:
        return error
    refs: dict[str, NodeRef | None] = {}
    for role, index in (
        ("value", action.value_index),
        ("control", action.control_index),
        ("inc", action.inc_index),
        ("dec", action.dec_index),
    ):
        if index is None:
            refs[role] = None
            continue
        node = ctx.node(index)
        if node is None:
            return "invalid element index"
        if role == "value" and node.editable:
            return (
                "adjust: value_index must be a non-editable element showing the "
                "value (not a text field)"
            )
        refs[role] = node_ref(node, ctx.root, variables, ctx.obs.locale)
    value = refs["value"]
    assert value is not None  # AiAction requires value_index
    buttons = refs["inc"] is not None and refs["dec"] is not None
    spec = AdjustSpec(
        target_template=(action.target_template or "").strip(),
        part=action.part or "whole",
        orientation=action.orientation or "vertical",
        value=value,
        control=None if buttons else refs["control"],
        inc=refs["inc"] if buttons else None,
        dec=refs["dec"] if buttons else None,
        display=printable(action.display).strip() if action.display else None,
    )
    return RecipeStep(type="adjust", adjust=spec)


def merge_offset(
    old: list[RecipeStep], new: list[RecipeStep], fresh: Fresh, pos: int
) -> int | None:
    """Where `new` can be merged into `old` (whole recipe, else the remaining steps).

    Merging needs the same step types AND a designated node for every step that had
    selectors, otherwise the merged recipe could not resolve either. None: no merge.
    """
    for offset in (0, pos):
        part = old[offset:]
        if len(part) != len(new):
            continue
        if all(
            a.type == b.type and (not a.selectors or i in fresh)
            for i, (a, b) in enumerate(zip(part, new, strict=True))
        ):
            return offset
    return None


def collapse_swipes(steps: list[RecipeStep]) -> list[RecipeStep]:
    """Consecutive swipes in one direction become one step (re-served until the
    next step's target shows up), so a recipe does not encode a list's length."""
    out: list[RecipeStep] = []
    run: list[RecipeStep] = []  # swipes in one direction, not emitted yet

    def flush(following: RecipeStep | None) -> None:
        # a run followed by a selector-less step (rel_point only, no target to
        # wait for) cannot be re-served "until visible": kept as given
        blind = following is not None and not following.selectors
        out.extend(run if blind else run[:1])
        run.clear()

    for step in steps:
        if step.type == "swipe" and (not run or step.direction == run[0].direction):
            run.append(step)
            continue
        if run:
            flush(step)
        if step.type == "swipe":
            run.append(step)
        else:
            out.append(step)
    if run:
        flush(None)
    return out


# swipes in a row a recipe may hold (task 21): a blind sequence on a picker wheel
# overshoots (one swipe can move several items); the AI re-observes after them
MAX_CONSECUTIVE_SWIPES = 3


def cap_swipes(
    steps: list[RecipeStep], limit: int = MAX_CONSECUTIVE_SWIPES
) -> list[RecipeStep]:
    """`steps` cut right after the `limit`-th consecutive swipe (any direction):
    everything after it is dropped, so the AI looks at the result first."""
    run = 0
    for pos, step in enumerate(steps):
        run = run + 1 if step.type == "swipe" else 0
        if run >= limit and pos + 1 < len(steps):
            return steps[: pos + 1]
    return steps


def merge_selectors(
    old: list[RecipeStep], new: list[RecipeStep], offset: int
) -> list[RecipeStep]:
    """Append `new[i]`'s selectors to `old[offset + i]` (one recipe, every language)."""
    merged = [step.model_copy(deep=True) for step in old]
    for i, fresh in enumerate(new):
        target = merged[offset + i]
        for sel in fresh.selectors:
            if sel not in target.selectors:
                target.selectors.append(sel)
        if target.need is None and fresh.need is not None:
            target.need = fresh.need
        if fresh.adjust is not None:  # the AI just designated its nodes again
            target.adjust = fresh.adjust.model_copy()
    return merged


def history_line(screen_name: str | None, step: RecipeStep) -> str:
    detail = step.field_role or step.text_template or ""
    return f"{screen_name or '?'}: {step.type} {detail}"


# ---- observation ---------------------------------------------------------------


def fingerprint(root: UiNode, obs: Observation, sparse_min: int) -> Fingerprint:
    args = (root, obs.package, obs.activity, obs.screen_size)
    try:
        return compute_fingerprint(*args, obs.screenshot, sparse_min)
    except Exception:  # noqa: BLE001 - undecodable screenshot: structure only
        return compute_fingerprint(*args, None, sparse_min)


# ---- thumbnails ------------------------------------------------------------------


def thumbnail(screenshot: bytes | None) -> bytes | None:
    """JPEG copy of the screenshot, longest side <= 360 px. None on any problem."""
    if not screenshot:
        return None
    try:
        with Image.open(io.BytesIO(screenshot)) as image:
            small = image.convert("RGB")
            small.thumbnail((THUMBNAIL_MAX, THUMBNAIL_MAX))
            buf = io.BytesIO()
            small.save(buf, format="JPEG", quality=80)
            return buf.getvalue()
    except Exception:  # noqa: BLE001 - a thumbnail must never break a run
        return None
