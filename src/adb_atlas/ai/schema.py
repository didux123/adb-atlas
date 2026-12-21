"""Request/response models exchanged with the AI navigator."""

from typing import Literal, Protocol

from pydantic import BaseModel

from adb_atlas.contract import MissingVariable


class VariableInfo(BaseModel):
    name: str
    kind: Literal["text", "secret", "file"]
    # text value; "filename (mime)" for files; None for secrets
    value: str | None = None


class NavigatorRequest(BaseModel):
    goal: str
    variables: list[VariableInfo]
    elements: list[str]
    screenshot: bytes | None = None
    history: list[str] = []
    previous_screen: str | None = None
    hint: str | None = None  # loop / failed recipe / unresolvable selector explanation


AiActionType = Literal[
    "tap",
    "long_press",
    "type_text",
    "swipe",
    "back",
    "home",
    "launch_app",
    "wait",
    "push_file",
    "need_variable",
]


class AiAction(BaseModel):
    type: AiActionType
    element_index: int | None = None
    rel_point: tuple[float, float] | None = None
    text_template: str | None = None
    direction: Literal["up", "down", "left", "right"] | None = None
    package: str | None = None
    file_var: str | None = None
    missing: MissingVariable | None = None
    field_role: str | None = None


class NavigatorResponse(BaseModel):
    screen_name: str
    screen_description: str
    is_obstacle: bool
    is_loading: bool = False
    actions: list[AiAction]
    goal_reached: bool
    impossible_reason: str | None = None


class NavigatorError(RuntimeError):
    """The navigator could not produce a valid response."""


class Navigator(Protocol):
    def decide(self, req: NavigatorRequest) -> NavigatorResponse: ...
