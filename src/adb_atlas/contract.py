"""Public contract between the calling tool and Atlas."""

import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ValidationError, field_validator, model_validator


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


class AppInfo(BaseModel):
    package: str
    version: str | None = None
    system: bool | None = None  # None = unknown; third-party apps are listed first


class DeviceInfo(BaseModel):
    """Profile of a phone (spec §5.10). None = unknown (kept on merge)."""

    model: str | None = None
    manufacturer: str | None = None
    android_version: str | None = None
    locale: str | None = None
    screen_size: tuple[int, int] | None = None
    apps: list[AppInfo] | None = None  # launchable apps; None = unknown, [] = none


# the closed list of questions a `query` action may ask the phone: no free shell
QueryKind = Literal["installed_apps", "current_app", "device_info"]


class Observation(BaseModel):
    ui_dump: str
    screenshot: bytes | None = None
    package: str
    activity: str | None = None
    screen_size: tuple[int, int]
    locale: str | None = None
    app_version: str | None = None
    # optional; when present Atlas upserts the profile of the run's device_id
    device_info: DeviceInfo | None = None


class Selector(BaseModel):
    resource_id: str | None = None
    structural_path: str | None = None
    text: str | None = None  # may contain {var} templates
    content_desc: str | None = None  # may contain {var} templates
    class_name: str | None = None
    locale: str | None = None
    # the label must match whatever the language: tapping this element changed its
    # own label (Follow → Following), so another label means another action
    strict: bool = False
    # strict, element without a label of its own: the one shown inside it
    inner_text: str | None = None
    # list row without a label of its own: the first text inside it. The row is found
    # by it, its rank depends on where the scroll stopped
    row_text: str | None = None
    # one of several look-alike controls (an "Add" button per row): the first other
    # text of its row, which tells it from the others
    within: str | None = None
    # meant by its place, whatever its label (first photo of a picker)
    positional: bool = False
    # button of a popup: hash of the message it answers ("": none). The same OK may
    # confirm anything, so it is pressed again only under the same message
    question: str | None = None
    # switch or box (the element, or the only one inside it): its state when learned.
    # In the other state the tap would undo the goal
    checked: bool | None = None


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
    "query",
    "done",
    "failed",
]


# what a missing input is, so the caller can route it to its own resolver
NeedKind = Literal["text", "otp_email", "otp_sms", "password", "choice", "file"]
# kinds whose value is always secret (masked everywhere, hidden when prompted)
SECRET_KINDS: frozenset[str] = frozenset({"otp_email", "otp_sms", "password"})
MAX_OPTIONS = 20
MAX_OPTION_LEN = 80
MAX_DESCRIPTION_LEN = 200
_NAME = re.compile(r"^\w+$")


def printable(text: str) -> str:
    """`text` without control/format characters (ESC, OSC, BEL, \r, NUL, C1...):
    an AI-written label can never drive a terminal."""
    return "".join(
        " " if ch in "\t\n" else ch
        for ch in text
        if ch in "\t\n" or not unicodedata.category(ch).startswith("C")
    )


class MissingVariable(BaseModel):
    """An input Atlas cannot know (need_variable): the caller supplies it with
    `run.provide({name: value})`, possibly after waiting (an email code)."""

    name: str
    description: str
    kind: NeedKind = "text"
    # always True for otp_email / otp_sms / password; may be set for other kinds
    secret: bool = False
    options: list[str] | None = None  # the visible choices, for kind "choice"

    @field_validator("description")
    @classmethod
    def _clean_description(cls, value: str) -> str:
        return printable(value)[:MAX_DESCRIPTION_LEN]

    @field_validator("options")
    @classmethod
    def _bounded_options(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        value = [printable(option) for option in value]
        if len(value) > MAX_OPTIONS:
            raise ValueError(f"at most {MAX_OPTIONS} options")
        if any(len(option) > MAX_OPTION_LEN for option in value):
            raise ValueError(f"options are at most {MAX_OPTION_LEN} characters")
        return value

    @model_validator(mode="after")
    def _secret_kinds(self) -> "MissingVariable":
        if self.kind in SECRET_KINDS:
            self.secret = True
        return self


class ResolvableSpec(BaseModel):
    """An input the caller knows how to supply on request (start_run resolvables):
    e.g. `ResolvableSpec(name="otp_email", kind="otp_email")` for a code it reads
    from its own mailbox. The AI reuses these names in need_variable."""

    name: str
    kind: NeedKind = "text"
    description: str = ""

    @field_validator("name")
    @classmethod
    def _identifier(cls, value: str) -> str:
        if not _NAME.match(value):
            raise ValueError("name must be letters, digits or _ (a {template} name)")
        return value

    @property
    def secret(self) -> bool:
        return self.kind in SECRET_KINDS


# what Atlas may create itself when the caller allows it (start_run generate)
GenerateKind = Literal["text", "password", "code"]
MAX_HINT_LEN = 200


class GenerateSpec(BaseModel):
    """A variable Atlas creates itself when a field needs it and the caller did
    not give it (start_run generate): "text" (a username...) is written by the AI
    within the screen's constraints and `hint`; "password" and "code" are drawn
    locally (`secrets`), never by the AI, and are Secret values."""

    name: str
    kind: GenerateKind = "text"
    hint: str = ""
    # password/code length (else read from the hint, e.g. "12" or "8-12");
    # clamped to 6-64 (password) / 4-12 (code)
    length: int | None = None

    @field_validator("name")
    @classmethod
    def _identifier(cls, value: str) -> str:
        if not _NAME.match(value):
            raise ValueError("name must be letters, digits or _ (a {template} name)")
        return value

    @field_validator("hint")
    @classmethod
    def _clean_hint(cls, value: str) -> str:
        return printable(value).strip()[:MAX_HINT_LEN]

    @property
    def secret(self) -> bool:
        return self.kind != "text"

    @classmethod
    def parse(cls, raw: str) -> "GenerateSpec":
        """`name[:kind[:hint]]` (the hint may itself contain ':'); ValueError."""
        name, _, rest = raw.strip().partition(":")
        kind, _, hint = rest.partition(":")
        try:
            return cls(name=name.strip(), kind=kind.strip() or "text", hint=hint)
        except ValidationError as exc:
            reason = exc.errors()[0]["msg"]
            raise ValueError(f"{raw.strip()!r}: {reason}") from None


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
    query: QueryKind | None = None
    # launch_app only: force-stop the app, then start it (fresh main screen);
    # the caller must honour it (task 18). Never set by Atlas inside a goal recipe
    cold: bool = False
    # type_text only: `text` holds a Secret and the field is not a password field, so
    # it will be readable on screen. Normal for a code; your tool may refuse others
    secret_in_plain_field: bool = False
    source: Literal["atlas", "ai"]
    screen_id: int | None = None
    confidence: float = 1.0
    reason: str = ""


class Outcome(BaseModel):
    ok: bool
    error: str | None = None
    # answer to a `query`: installed_apps → {"apps": [{"package", "version"}]},
    # current_app → {"package", "activity"}, device_info → DeviceInfo fields
    data: dict[str, Any] | None = None


RunStatus = Literal["running", "done", "aborted", "failed", "expired"]


def merge_resolvable(
    missing: MissingVariable, spec: ResolvableSpec | None
) -> MissingVariable:
    """A need of a name the caller declared: the caller's secrecy always wins
    (secret if either says so) and its kind replaces a plain "text" kind."""
    if spec is None or spec.name != missing.name:
        return missing
    kind = spec.kind if missing.kind == "text" else missing.kind
    secret = missing.secret or spec.secret or kind in SECRET_KINDS
    if kind == missing.kind and secret == missing.secret:
        return missing
    return missing.model_copy(update={"kind": kind, "secret": secret})
