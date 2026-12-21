"""Public contract between the calling tool and Atlas."""

from typing import Literal

from pydantic import BaseModel


class File(BaseModel):
    path: str
    mime: str | None = None


class Secret:
    """A sensitive value that never appears in repr/str/logs."""

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret(***)"

    __str__ = __repr__


VariableValue = str | File | Secret


class Observation(BaseModel):
    ui_dump: str
    screenshot: bytes | None = None
    package: str
    activity: str | None = None
    screen_size: tuple[int, int]
    locale: str | None = None
    app_version: str | None = None


class Selector(BaseModel):
    resource_id: str | None = None
    structural_path: str | None = None
    text: str | None = None  # may contain {var} templates
    content_desc: str | None = None  # may contain {var} templates
    class_name: str | None = None
    locale: str | None = None


class Target(BaseModel):
    selector: Selector | None = None
    bounds: tuple[int, int, int, int] | None = None
    rel_point: tuple[float, float] | None = None


ActionType = Literal[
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
    "done",
    "failed",
]


class MissingVariable(BaseModel):
    name: str
    description: str


class Action(BaseModel):
    type: ActionType
    target: Target | None = None
    text: str | None = None
    package: str | None = None
    # swipe: the direction the FINGER moves ("up" reveals items further down a list)
    direction: Literal["up", "down", "left", "right"] | None = None
    file_var: str | None = None
    file_path: str | None = None
    missing: MissingVariable | None = None
    source: Literal["atlas", "ai"]
    screen_id: int | None = None
    confidence: float = 1.0
    reason: str = ""


class Outcome(BaseModel):
    ok: bool
    error: str | None = None


RunStatus = Literal["running", "done", "aborted", "failed", "expired"]
