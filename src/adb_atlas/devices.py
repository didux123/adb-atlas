"""Device profile helpers (spec §5.10): query answers → profile, apps for the AI."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from adb_atlas.contract import AppInfo, DeviceInfo, QueryKind

MAX_PROMPT_APPS = 300  # packages listed to the AI; the rest is only counted
_PROFILE_KEYS = (
    "model",
    "manufacturer",
    "android_version",
    "locale",
    "screen_size",
    "apps",
)


def installed_packages(device: dict[str, Any] | None) -> list[str] | None:
    """Sorted, unique launchable packages of a stored profile; None if unknown."""
    if device is None or device.get("apps") is None:
        return None
    return sorted({app["package"] for app in device["apps"]})


def _apps(raw: Any) -> list[AppInfo] | None:
    """Loose parse of an app list: dicts with a package, or bare package strings."""
    if not isinstance(raw, list):
        return None
    out: list[AppInfo] = []
    for item in raw:
        if isinstance(item, str) and item:
            out.append(AppInfo(package=item))
        elif isinstance(item, dict):
            try:
                out.append(AppInfo.model_validate(item))
            except ValidationError:
                continue
    return out


def device_info_from_data(kind: QueryKind, data: Any) -> DeviceInfo | None:
    """Profile update carried by a query answer (only known, valid keys)."""
    if not isinstance(data, dict):
        return None
    if kind == "installed_apps":
        apps = _apps(data.get("apps"))
        return DeviceInfo(apps=apps) if apps is not None else None
    if kind != "device_info":
        return None
    fields: dict[str, Any] = {}
    for key in _PROFILE_KEYS:
        if key not in data:
            continue
        if key == "apps":
            apps = _apps(data[key])
            if apps is not None:
                fields[key] = apps
            continue
        try:  # validate key by key: one bad field never drops the others
            fields[key] = getattr(DeviceInfo.model_validate({key: data[key]}), key)
        except ValidationError:
            continue
    return DeviceInfo(**fields) if fields else None


def query_result(
    kind: QueryKind, data: Any, *, error: str | None = None
) -> dict[str, Any]:
    """What the next AI request learns from a query answer."""
    if error is not None or not isinstance(data, dict):
        reason = error or "no data returned"
        return {"query": kind, "error": f"query failed: {reason}"}
    if kind == "installed_apps":  # the list itself goes to "Installed apps"
        apps = data.get("apps")
        count = len(apps) if isinstance(apps, list) else 0
        return {"query": kind, "result": f"{count} apps, see Installed apps"}
    return {"query": kind, "result": data}
