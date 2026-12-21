"""Builders shared by the engine tests."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from adb_atlas.ai.schema import AiAction, NavigatorResponse
from adb_atlas.contract import Observation
from adb_atlas.screen.parse import SYSTEMUI_PACKAGE, iter_nodes, parse_dump

FIXTURES = Path(__file__).parent.parent / "fixtures" / "dumps"
SCREEN_SIZE = (1080, 2400)


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _package(xml: str) -> str:
    root = parse_dump(xml)
    for node in iter_nodes(root):
        if node.package and node.package != SYSTEMUI_PACKAGE:
            return node.package
    return "com.example.app"


def obs(name: str, **kw) -> Observation:
    """Observation from a valid dump fixture; package read from the dump."""
    xml = read_fixture(name)
    fields = {"ui_dump": xml, "package": _package(xml), "screen_size": SCREEN_SIZE}
    fields.update(kw)
    return Observation(**fields)


def obs_xml(xml: str, **kw) -> Observation:
    """Observation from dump text (e.g. a fixture edited by a test)."""
    fields = {"ui_dump": xml, "package": _package(xml), "screen_size": SCREEN_SIZE}
    fields.update(kw)
    return Observation(**fields)


def obs_raw(name: str, package: str = "com.example.app", **kw) -> Observation:
    """Observation from any fixture (broken dumps included), package given."""
    fields = {
        "ui_dump": read_fixture(name),
        "package": package,
        "screen_size": SCREEN_SIZE,
    }
    fields.update(kw)
    return Observation(**fields)


def resp(
    name: str = "Écran",
    actions: list[AiAction] | None = None,
    *,
    goal_reached: bool = False,
    is_obstacle: bool = False,
    is_loading: bool = False,
    impossible_reason: str | None = None,
    description: str = "desc",
    screen_instance: list[str] | None = None,
) -> NavigatorResponse:
    return NavigatorResponse(
        screen_name=name,
        screen_description=description,
        is_obstacle=is_obstacle,
        is_loading=is_loading,
        actions=actions or [],
        goal_reached=goal_reached,
        impossible_reason=impossible_reason,
        screen_instance=screen_instance or [],
    )


def ai_tap(idx: int, **kw) -> AiAction:
    return AiAction(type="tap", element_index=idx, **kw)


def ai_type(idx: int, tpl: str, **kw) -> AiAction:
    return AiAction(type="type_text", element_index=idx, text_template=tpl, **kw)


def idx_of(fixture: str, rid: str | None = None, text: str | None = None) -> int:
    """Index of the first node whose resource id ends with `rid` and/or text equals `text`."""
    root = parse_dump(read_fixture(fixture))
    for node in iter_nodes(root):
        if rid is not None and not node.resource_id.endswith(rid):
            continue
        if text is not None and node.text != text:
            continue
        return node.index
    raise LookupError(f"no node rid={rid!r} text={text!r} in {fixture}")


def png(size: tuple[int, int] = (1080, 2400), color: str = "navy") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()
