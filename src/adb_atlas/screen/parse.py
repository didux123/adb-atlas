"""Parse `uiautomator dump` XML into a typed node tree."""

from __future__ import annotations

import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

SYSTEMUI_PACKAGE = "com.android.systemui"
_KEYBOARD = re.compile(r"inputmethod|keyboard|swiftkey|honeyboard|\.ime(\.|$)")
_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
_END_TAG = "</hierarchy>"


class InvalidDump(ValueError):
    """The dump is empty, not XML, or contains no node."""


@dataclass(eq=False)
class UiNode:
    index: int
    class_name: str
    resource_id: str = ""
    text: str = ""
    content_desc: str = ""
    hint: str = ""  # hint text, when the dump has a `hint` attribute
    package: str = ""
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    clickable: bool = False
    long_clickable: bool = False
    editable: bool = False
    scrollable: bool = False
    checkable: bool = False
    checked: bool = False
    enabled: bool = True
    selected: bool = False
    password: bool = False
    children: list[UiNode] = field(default_factory=list, repr=False)
    parent: UiNode | None = field(default=None, repr=False)
    sibling_rank: int = 0


def _flag(el: ET.Element, name: str) -> bool:
    return el.get(name, "false") == "true"


def _bounds(raw: str) -> tuple[int, int, int, int]:
    m = _BOUNDS.fullmatch(raw.strip())
    if not m:
        return (0, 0, 0, 0)
    x1, y1, x2, y2 = (int(g) for g in m.groups())
    return (x1, y1, x2, y2)


def _make(el: ET.Element, parent: UiNode) -> UiNode:
    class_name = el.get("class", "")
    password = _flag(el, "password")
    editable = class_name.endswith("EditText") or (_flag(el, "focusable") and password)
    return UiNode(
        index=-2,  # assigned after filtering
        class_name=class_name,
        resource_id=el.get("resource-id", ""),
        text=el.get("text", ""),
        content_desc=el.get("content-desc", ""),
        hint=el.get("hint", ""),
        package=el.get("package", ""),
        bounds=_bounds(el.get("bounds", "")),
        clickable=_flag(el, "clickable"),
        long_clickable=_flag(el, "long-clickable"),
        editable=editable,
        scrollable=_flag(el, "scrollable"),
        checkable=_flag(el, "checkable"),
        checked=_flag(el, "checked"),
        enabled=_flag(el, "enabled") if el.get("enabled") is not None else True,
        selected=_flag(el, "selected"),
        password=password,
        parent=parent,
    )


def _build(el: ET.Element, parent: UiNode) -> None:
    ranks: Counter[str] = Counter()
    for child_el in el.findall("node"):
        if child_el.get("package", "") == SYSTEMUI_PACKAGE:
            continue
        node = _make(child_el, parent)
        node.sibling_rank = ranks[node.class_name]
        ranks[node.class_name] += 1
        parent.children.append(node)
        _build(child_el, node)


def parse_dump(xml: str) -> UiNode:
    """Return a synthetic root (index -1, class "hierarchy") holding the dump's nodes.

    `com.android.systemui` subtrees are dropped. Raises InvalidDump on empty,
    non-XML or node-less input.
    """
    text = xml.strip()
    if not text:
        raise InvalidDump("empty dump")
    starts = [i for i in (text.find("<?xml"), text.find("<hierarchy")) if i >= 0]
    if starts:  # MIUI may print an error/stack trace before a valid dump
        text = text[min(starts) :]
    end = text.find(_END_TAG)
    if end != -1:  # adb may append "UI hierchary dumped to: ..." after the XML
        text = text[: end + len(_END_TAG)]
    try:
        hierarchy = ET.fromstring(text)
    except ET.ParseError as e:
        raise InvalidDump(f"not XML: {text[:80]!r}") from e
    if hierarchy.tag != "hierarchy" or hierarchy.find("node") is None:
        raise InvalidDump("dump has no node")
    root = UiNode(index=-1, class_name="hierarchy")
    _build(hierarchy, root)
    if not root.children:
        raise InvalidDump("no app nodes")
    _keyboard_last(root)
    for i, node in enumerate(iter_nodes(root)):
        node.index = i
    return root


def is_keyboard(n: UiNode) -> bool:
    return bool(_KEYBOARD.search(n.package))


def _keyboard_last(root: UiNode) -> None:
    """Android lists the keyboard's window first: moved last, so that opening it
    does not shift the position of the app's own window."""
    root.children.sort(key=is_keyboard)
    ranks: Counter[str] = Counter()
    for node in root.children:
        node.sibling_rank = ranks[node.class_name]
        ranks[node.class_name] += 1


def without_keyboard(root: UiNode) -> UiNode:
    """The page alone: an open keyboard says nothing about which screen it is.
    The same root when there is no keyboard, or nothing else (its own settings)."""
    page = [n for n in root.children if not is_keyboard(n)]
    if not page or len(page) == len(root.children):
        return root
    return UiNode(index=-1, class_name=root.class_name, children=page)


def iter_nodes(root: UiNode) -> Iterator[UiNode]:
    """Preorder traversal, excluding the synthetic root."""
    stack = list(reversed(root.children))
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _is_interactive(n: UiNode) -> bool:
    return n.clickable or n.long_clickable or n.editable or n.checkable or n.scrollable


def interactive_nodes(root: UiNode) -> list[UiNode]:
    return [n for n in iter_nodes(root) if _is_interactive(n)]


def shows_hint(n: UiNode) -> bool:
    """An empty field exposing its hint as text (Android 8+), when the hint is known."""
    return bool(n.hint) and n.text == n.hint


def local_state(root: UiNode) -> str:
    """Hash of the state of interactive nodes (field filled, enabled, checked, selected).

    Ignores texts, so changing list content or language does not alter it. A field
    whose text is its hint counts as empty.
    """
    state = [
        (
            n.editable and bool(n.text) and not shows_hint(n),
            n.enabled,
            n.checked,
            n.selected,
        )
        for n in interactive_nodes(root)
    ]
    return hashlib.sha1(repr(state).encode()).hexdigest()


def field_texts(root: UiNode) -> str:
    """Hash of the texts of editable fields.

    Ephemeral progress signal for a run (did typing change a field, even when the
    dump has no hint and the empty field showed its hint as text?). It may reflect
    typed secrets, so it must never be stored.
    """
    texts = [n.text for n in iter_nodes(root) if n.editable]
    return hashlib.sha1("\x1f".join(texts).encode()).hexdigest()


def scroll_content(root: UiNode) -> str:
    """Hash of the texts shown inside scrollable containers (list rows).

    Ephemeral progress signal for a run (did a swipe move the list?). It reflects
    user content, so it must never be stored.
    """
    texts: list[str] = []
    for n in iter_nodes(root):
        if n.scrollable:
            texts.extend(f"{d.text}\x1f{d.content_desc}" for d in iter_nodes(n))
            texts.append("\x1e")
    return hashlib.sha1("\n".join(texts).encode()).hexdigest()


LIST_VIEW = re.compile(r"RecyclerView|ListView|GridView")


def fixed_texts(root: UiNode) -> frozenset[str]:
    """Texts shown outside lists and fields, digits left out (a clock, a counter).

    Ephemeral progress signal for a run (a title or a step that changed while the
    structure did not). It reflects user content, so it must never be stored.
    """
    out: set[str] = set()

    def walk(n: UiNode) -> None:
        for child in n.children:
            if (
                child.scrollable
                or child.editable
                or child.package == SYSTEMUI_PACKAGE
                or LIST_VIEW.search(child.class_name)
            ):
                continue
            out.add(words(child.text))
            walk(child)

    walk(root)
    return frozenset(out)


def _has_area(n: UiNode) -> bool:
    x1, y1, x2, y2 = n.bounds
    return x2 > x1 and y2 > y1


def is_loading(root: UiNode) -> bool:
    spinner = any(
        n.class_name.endswith("ProgressBar") and _has_area(n) for n in iter_nodes(root)
    )
    if not spinner:
        return False
    static = [n for n in interactive_nodes(root) if not n.scrollable]
    return len(static) < 2


# a window covering less than this part of the screen is a dialog
_DIALOG_AREA = 0.8


def is_dialog(root: UiNode, screen_size: tuple[int, int]) -> bool:
    """The dump is a window smaller than the screen. False without bounds."""
    boxes = [n.bounds for n in root.children if _has_area(n)]
    if not boxes:
        return False
    width = max(b[2] for b in boxes) - min(b[0] for b in boxes)
    height = max(b[3] for b in boxes) - min(b[1] for b in boxes)
    return width * height < _DIALOG_AREA * screen_size[0] * screen_size[1]


def words(label: str) -> str:
    """A label without digits, spaces and punctuation."""
    kept = (c for c in label if unicodedata.category(c)[0] not in "NPZC")
    return "".join(kept).casefold()


def _short_class(class_name: str) -> str:
    return class_name.rsplit(".", 1)[-1]


def _quote(value: str) -> str:
    return '"' + " ".join(value.split()).replace('"', "'") + '"'


_FLAGS = (
    "clickable", "long_clickable", "editable", "checkable", "checked", "scrollable", "selected",
)  # fmt: skip


def compact_elements(
    root: UiNode, redact: Callable[[str], str] | None = None
) -> list[str]:
    """One line per interactive or text-bearing node, for prompts.

    `redact`, when given, rewrites text and description values only (never the
    index, ids or bounds), e.g. to hide secret values.
    """
    clean = redact or (lambda value: value)
    lines: list[str] = []
    for n in iter_nodes(root):
        if not (_is_interactive(n) or n.text or n.content_desc):
            continue
        if is_keyboard(n) and len(n.text or n.content_desc) < 2:
            continue  # letters are typed, never tapped; "Next" or "Search" are kept
        parts = [f"#{n.index}", _short_class(n.class_name)]
        if n.text:
            hidden = n.password and not shows_hint(n)
            parts.append(f"text={_quote('•••' if hidden else clean(n.text))}")
        if n.content_desc:
            parts.append(f"desc={_quote(clean(n.content_desc))}")
        if n.resource_id:
            parts.append(f"id={_quote(n.resource_id)}")
        x1, y1, x2, y2 = n.bounds
        parts.append(f"[{x1},{y1},{x2},{y2}]")
        parts.extend(f.replace("_", "-") for f in _FLAGS if getattr(n, f))
        if n.password:
            parts.append("password")
        if not n.enabled:
            parts.append("disabled")
        lines.append(" ".join(parts))
    return lines
