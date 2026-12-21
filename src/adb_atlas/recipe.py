"""Recipe step model (learned, variable-templated actions)."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel

from adb_atlas.contract import ActionType, MissingVariable, Selector


class RecipeStep(BaseModel):
    type: ActionType
    selectors: list[Selector] = []  # alternatives (e.g. per language), tried in order
    rel_point: tuple[float, float] | None = None
    text_template: str | None = None
    direction: Literal["up", "down", "left", "right"] | None = None
    package: str | None = None
    file_var: str | None = None
    missing: MissingVariable | None = None
    field_role: str | None = None
    # type_text of an input the caller supplied after need_variable (task 17): what
    # to ask again, without the AI, when a replay lacks that variable
    need: MissingVariable | None = None
    # launch_app: cold start (force-stop then start); learned steps keep it
    cold: bool = False


def step_signatures(step: RecipeStep) -> set[str]:
    """Stable identity of a step for matching an edge against a recipe: action type
    plus one hash per selector (a merged recipe keeps the old selectors, so sharing
    one is enough). Without selectors: type plus coordinates/direction/package."""
    if step.selectors:
        return {
            f"{step.type}|"
            + hashlib.sha256(
                json.dumps(
                    sel.model_dump(mode="json"), sort_keys=True, ensure_ascii=False
                ).encode()
            ).hexdigest()
            for sel in step.selectors
        }
    rest = json.dumps(
        [step.rel_point, step.direction, step.package], ensure_ascii=False
    )
    return {f"{step.type}|{rest}"}
