"""Recipe step model (learned, variable-templated actions)."""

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
