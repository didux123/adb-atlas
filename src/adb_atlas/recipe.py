"""Recipe step model (learned, variable-templated actions)."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field

from adb_atlas.adjust import AdjustPart, Orientation
from adb_atlas.contract import ActionType, MissingVariable, Selector

# a recipe step may also be an `adjust` (task 22): Atlas serves it as plain
# swipe/tap Actions, never as an Action of its own
StepType = ActionType | Literal["adjust"]


class NodeRef(BaseModel):
    """A node of an adjust step: a selector without text or description (a
    wheel's text is its value, it changes) and the node's rank among the nodes
    that selector matches (three identical day/month/year wheels)."""

    selector: Selector
    rank: int = 0


class AdjustSpec(BaseModel):
    """What an `adjust` step sets and how (templates only, never values)."""

    target_template: str  # e.g. "{birthday}"
    part: AdjustPart = "whole"
    orientation: Orientation = "vertical"
    value: NodeRef  # node showing the current value: read only, never typed into
    control: NodeRef | None = None  # the wheel to swipe, or:
    inc: NodeRef | None = None  # + / - buttons
    dec: NodeRef | None = None
    # how the target looks on this screen (text values, e.g. "Oct"): this run
    # only, value-derived, so never stored (excluded from every dump)
    display: str | None = Field(default=None, exclude=True)
    # what the value node showed when `display` was given ("": not readable)
    display_saw: str = Field(default="", exclude=True)


class RecipeStep(BaseModel):
    type: StepType
    selectors: list[Selector] = []  # alternatives (e.g. per language), tried in order
    rel_point: tuple[float, float] | None = None
    text_template: str | None = None
    direction: Literal["up", "down", "left", "right"] | None = None
    package: str | None = None
    file_var: str | None = None
    missing: MissingVariable | None = None
    field_role: str | None = None
    # a step using an input the caller supplied after need_variable (task 17), or one
    # nobody gave (task 23): what to ask, without the AI, when a run lacks it
    need: MissingVariable | None = None
    # launch_app: cold start (force-stop then start); learned steps keep it
    cold: bool = False
    adjust: AdjustSpec | None = None  # type "adjust" only (task 22)


def step_signatures(step: RecipeStep) -> set[str]:
    """Stable identity of a step for matching an edge against a recipe: action type
    plus one hash per place designated (id and path; sharing one is enough). Labels
    are left out: a selector's label rules may change after the edge was recorded,
    and navigation must still recognise a Send button. Without selectors: type plus
    coordinates/direction/package."""
    if step.selectors:
        return {
            f"{step.type}|"
            + hashlib.sha256(
                json.dumps(
                    [sel.resource_id, sel.structural_path]
                    if sel.resource_id or sel.structural_path
                    else [sel.text, sel.content_desc],
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            for sel in step.selectors
        }
    rest = json.dumps(
        [step.rel_point, step.direction, step.package], ensure_ascii=False
    )
    return {f"{step.type}|{rest}"}
