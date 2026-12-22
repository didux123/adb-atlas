"""Request/response models exchanged with the AI navigator."""

import threading
from collections.abc import Sequence
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, Field, field_validator, model_validator

from adb_atlas.adjust import AdjustPart, Orientation
from adb_atlas.contract import GenerateSpec, MissingVariable, QueryKind, ResolvableSpec
from adb_atlas.generate import text_value_problem
from adb_atlas.templates import literal_leaks


class VariableInfo(BaseModel):
    name: str
    kind: Literal["text", "secret", "file"]
    # text value; "filename (mime)" for files; None for secrets
    value: str | None = None

    @model_validator(mode="after")
    def _no_secret_value(self) -> "VariableInfo":
        if self.kind == "secret":
            self.value = None
        return self


class NavigatorRequest(BaseModel):
    goal: str
    variables: list[VariableInfo]
    elements: list[str]
    screenshot: bytes | None = None
    history: list[str] = []
    previous_screen: str | None = None
    hint: str | None = None  # loop / failed recipe / unresolvable selector explanation
    # launchable packages of the device, sorted, at most MAX_PROMPT_APPS; None = unknown
    installed_apps: list[str] | None = None
    installed_apps_omitted: int = 0  # packages left out of the list above
    query_result: dict[str, Any] | None = None  # answer to the previous `query`
    # variables identifying an entity (contact, user, profile...), per the caller
    entity_vars: list[str] = []
    # inputs the caller can supply on request (need_variable), not given yet
    resolvables: list[ResolvableSpec] = []
    # variables Atlas may create itself (task 21); text ones are written by the AI
    generatable: list[GenerateSpec] = []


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
    "query",
    "adjust",
]


class AiAction(BaseModel):
    type: AiActionType
    element_index: int | None = None
    rel_point: (
        tuple[Annotated[float, Field(ge=0, le=1)], Annotated[float, Field(ge=0, le=1)]]
        | None
    ) = None
    text_template: str | None = None
    direction: Literal["up", "down", "left", "right"] | None = Field(
        default=None,
        description='swipe "direction" is the direction the FINGER moves: "up" scrolls content to reveal items further down a list/feed; "down" reveals items above (back to top / pull to refresh); "left"/"right" move horizontal pagers and carousels.',
    )
    package: str | None = None
    file_var: str | None = None
    missing: MissingVariable | None = None
    field_role: str | None = None
    query: QueryKind | None = None
    positional: bool = Field(
        default=False,
        description="the element_index element is meant by its place, not by its "
        "label, which changes at each visit (first photo of a picker, a tab with "
        "an unread counter).",
    )
    # adjust (task 22): set a wheel / picker / +- stepper to a goal variable
    control_index: int | None = Field(
        default=None,
        description="adjust: #N of the wheel/picker to swipe (or use inc/dec_index).",
    )
    value_index: int | None = Field(
        default=None,
        description="adjust: #N of the element showing the current value (the "
        "wheel itself, its centre item, or a separate label or text field: it is "
        "only read; never a password field).",
    )
    inc_index: int | None = Field(
        default=None, description="adjust: #N of the + button of a stepper."
    )
    dec_index: int | None = Field(
        default=None, description="adjust: #N of the - button of a stepper."
    )
    orientation: Orientation | None = Field(
        default=None, description="adjust: wheel axis (default vertical)."
    )
    target_template: str | None = Field(
        default=None,
        description="adjust: the template of the listed variable to reach.",
    )
    part: AdjustPart | None = Field(
        default=None,
        description="adjust: which part of the variable the control sets "
        "(year, month, day, hour, minute; default whole).",
    )
    display: str | None = Field(
        default=None,
        description="adjust: the target as a word, exactly as it is written in the "
        'element of value_index (e.g. "Oct"), when shown as text; else null.',
    )

    @model_validator(mode="after")
    def _required_fields(self) -> "AiAction":
        t = self.type
        if t == "adjust":
            if self.value_index is None or not self.target_template:
                raise ValueError("adjust requires value_index and target_template")
            buttons = self.inc_index is not None and self.dec_index is not None
            if self.control_index is None and not buttons:
                raise ValueError(
                    "adjust requires control_index or both inc_index and dec_index"
                )
        if (
            t in ("tap", "long_press")
            and self.element_index is None
            and self.rel_point is None
        ):
            raise ValueError(f"{t} requires element_index or rel_point")
        if t == "type_text" and (self.element_index is None or not self.text_template):
            raise ValueError("type_text requires element_index and text_template")
        if t == "swipe" and self.direction is None:
            raise ValueError("swipe requires direction")
        if t == "launch_app" and not self.package:
            raise ValueError("launch_app requires package")
        if t == "push_file" and not self.file_var:
            raise ValueError("push_file requires file_var")
        if t == "need_variable" and self.missing is None:
            raise ValueError("need_variable requires missing")
        if t == "query" and self.query is None:
            raise ValueError("query requires query")
        return self


class InstanceRef(BaseModel):
    """A goal variable a screen is specific to, and the element showing it."""

    template: str = Field(description='One variable template, e.g. "{contact}".')
    element_index: int | None = Field(
        default=None,
        description="#N of the non-editable element that shows this instance on "
        "the screen (e.g. the conversation header, the profile name); null if none.",
    )


class NavigatorResponse(BaseModel):
    screen_name: str
    screen_description: str
    is_obstacle: bool
    is_loading: bool = False
    actions: list[AiAction]
    goal_reached: bool
    impossible_reason: str | None = None
    is_app_home: bool = Field(
        default=False,
        description="True when this screen is the app's main/home screen: the one "
        "a fresh launch of the app shows (main list, feed, dashboard). Never for a "
        "detail, thread, conversation, form, dialog or popup.",
    )
    screen_instance: list[InstanceRef] = Field(
        default=[],
        description="The goal variables this screen is specific to, each with the "
        'element showing it, e.g. [{"template": "{contact}", "element_index": 2}] '
        "for a conversation whose header shows that contact; [] = the screen is the "
        "same whatever the variables (generic).",
    )

    generated: dict[str, str] = Field(
        default={},
        description="Values you create for generatable TEXT variables, by name "
        '(e.g. {"username": "lea_martin_93"}): only when a field needs one that '
        "has no value yet, or to replace a refused one (with a need_variable action "
        "of that name). Never for password/code.",
    )

    @field_validator("screen_instance", mode="before")
    @classmethod
    def _plain_templates(cls, value: Any) -> Any:
        """A bare "{contact}" entry is accepted (no element)."""
        if isinstance(value, list):
            return [{"template": v} if isinstance(v, str) else v for v in value]
        return value

    def instance_templates(self) -> list[str]:
        return [ref.template for ref in self.screen_instance]


def generated_error(
    resp: NavigatorResponse, specs: Sequence[GenerateSpec]
) -> str | None:
    """Why the answer's `generated` values are refused (None: valid). Names the
    caller does not let Atlas create are ignored (never used: the caller is asked);
    the others must be of kind text; printable, <= 100 characters; never written
    literally in a text_template (the recipe references {name})."""
    if not resp.generated:
        return None
    kinds = {spec.name: spec.kind for spec in specs}
    for name, value in resp.generated.items():
        kind = kinds.get(name)
        if kind is None:
            continue
        if kind != "text":
            return (
                f'"generated" must not contain {name}: a {kind} is created by '
                "Atlas, never by you (use {" + name + "} in the recipe)"
            )
        problem = text_value_problem(value)
        if problem is not None:
            return f'"generated" value of {name} {problem}'
    leaked = sorted(
        {
            name
            for action in resp.actions
            if action.text_template
            for name in literal_leaks(action.text_template, resp.generated)
        }
    )
    if leaked:
        return (
            "Your text_template contains the literal generated value of "
            f"{', '.join(leaked)}. Use the {{name}} template, the value goes in "
            '"generated" only.'
        )
    return None


class AiAttempt(BaseModel):
    """One LLM call of a decision: raw text or error (never redacted here)."""

    raw_response: str | None = None
    error: str | None = None
    latency_ms: int = 0


class AiCallTrace(BaseModel):
    """What one `decide` did, for the AI log (optional `last_call` of a navigator)."""

    model: str | None = None
    attempts: list[AiAttempt] = []
    response: NavigatorResponse | None = None


class PerThreadTrace:
    """Gives a navigator a `last_call` of its own in each thread: runs sharing one
    navigator from several threads never log each other's calls."""

    def __init__(self) -> None:
        self._traces = threading.local()

    @property
    def last_call(self) -> AiCallTrace | None:
        return getattr(self._traces, "last_call", None)

    @last_call.setter
    def last_call(self, trace: AiCallTrace | None) -> None:
        self._traces.last_call = trace


class NavigatorError(RuntimeError):
    """The navigator could not produce a valid response."""


class Navigator(Protocol):
    """`decide` only; a navigator MAY also expose `last_call: AiCallTrace | None`,
    the trace of its latest decide (read with getattr by the engine). When one
    navigator serves runs in several threads, it must be per thread: inherit from
    `PerThreadTrace`."""

    def decide(self, req: NavigatorRequest) -> NavigatorResponse: ...
