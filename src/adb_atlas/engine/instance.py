"""Instance-specific screens (task 15): is the instance a screen is specific to shown?

The AI declares, per answer, the goal variables a screen is specific to
(`screen_instance`, e.g. ``["{contact}"]`` for a conversation). Such a screen has
the same fingerprint whatever the instance, so before replaying its recipe Atlas
checks that every template, rendered with the run's variables, appears in the
dump. App-agnostic: only the node texts are compared, never an app-specific id.

Normalisation: casefold, keep letters and digits only (``06 12-34`` → ``061234``).
A digit-only value (phone number, id) is compared with the digits of each node:
when both have at least 9 digits, the value's trailing 9 digits must appear in the
node's digits (``+33 6 12 34 56 78`` matches ``06 12 34 56 78``); otherwise the
node's digits must equal the value's. Other values: substring of a node's
normalised text or content-desc. Editable fields (what Atlas typed) and the system
UI (status bar, notifications) never count. A Secret is never checked (treated as
not shown: the AI is asked), a File is checked by its file name.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping

from adb_atlas.contract import File, Secret, VariableValue
from adb_atlas.screen.parse import SYSTEMUI_PACKAGE, UiNode, iter_nodes

TEMPLATE = re.compile(r"\{(\w+)\}")
TRAILING_DIGITS = 9


def normalise(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def invalid_templates(templates: Iterable[str], names: set[str]) -> list[str]:
    """Entries that are not exactly one `{name}` of a known variable."""
    bad: list[str] = []
    for entry in templates:
        m = TEMPLATE.fullmatch(entry.strip())
        if m is None or m.group(1) not in names:
            bad.append(entry)
    return bad


def instance_error(bad: list[str]) -> str:
    listed = ", ".join(bad)
    return (
        f"screen_instance entries {listed} are invalid: each entry must be one "
        "template {name} of a listed variable (or leave screen_instance empty)."
    )


def clean(templates: Iterable[str]) -> list[str]:
    """Stored form: stripped, deduplicated, in order."""
    return list(dict.fromkeys(t.strip() for t in templates))


def mismatch_hint(templates: Iterable[str]) -> str:
    listed = ", ".join(templates)
    return f"this screen is specific to {listed}: the shown instance does not match"


def _texts(root: UiNode) -> list[str]:
    out: list[str] = []
    for node in iter_nodes(root):
        if node.editable or node.package == SYSTEMUI_PACKAGE:
            continue
        out += [t for t in (node.text, node.content_desc) if t]
    return out


def _value(name: str, variables: Mapping[str, VariableValue]) -> str | None:
    """Text to look for; None when it can never be checked (Secret, missing)."""
    value = variables.get(name)
    if value is None or isinstance(value, Secret):
        return None
    if isinstance(value, File):
        return os.path.basename(value.path)
    return value


def _shown(value: str, texts: list[str]) -> bool:
    norm = normalise(value)
    if not norm:
        return False
    if norm.isdigit():
        for text in texts:
            digits = _digits(text)
            if len(norm) >= TRAILING_DIGITS and len(digits) >= TRAILING_DIGITS:
                if norm[-TRAILING_DIGITS:] in digits:
                    return True
            elif digits == norm:
                return True
        return False
    return any(norm in normalise(text) for text in texts)


def instance_shown(
    templates: Iterable[str], variables: Mapping[str, VariableValue], root: UiNode
) -> bool:
    """Every template's rendered value appears on the screen ([] = generic: True)."""
    templates = list(templates)
    if not templates:
        return True
    texts = _texts(root)
    for template in templates:
        m = TEMPLATE.fullmatch(template.strip())
        value = _value(m.group(1), variables) if m else None
        if value is None or not _shown(value, texts):
            return False
    return True
