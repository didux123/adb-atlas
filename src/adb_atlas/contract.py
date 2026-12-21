"""Public contract between the calling tool and Atlas."""

from typing import Any, Literal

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
    query: QueryKind | None = None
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
