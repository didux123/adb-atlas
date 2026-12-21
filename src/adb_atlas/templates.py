"""Variable templating: render `{name}` placeholders and templatize literals."""

import os
import re
from collections.abc import Mapping

from adb_atlas.contract import File, Secret, VariableValue

_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_MIN_LEN = 2


def render(template: str, variables: Mapping[str, VariableValue]) -> str:
    def sub(m: re.Match[str]) -> str:
        value = variables[m.group(1)]  # KeyError if unknown
        if isinstance(value, Secret):
            return value.reveal()
        if isinstance(value, File):
            return os.path.basename(value.path)
        return value

    return _PLACEHOLDER.sub(sub, template)


def _text_vars(variables: Mapping[str, VariableValue]) -> dict[str, str]:
    return {
        n: v for n, v in variables.items() if isinstance(v, str) and len(v) >= _MIN_LEN
    }


def _pattern(values: list[str]) -> re.Pattern[str]:
    alts = "|".join(re.escape(v) for v in sorted(values, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alts})(?!\w)", re.IGNORECASE)


def templatize(text: str, variables: Mapping[str, VariableValue]) -> str:
    tv = _text_vars(variables)
    if not tv:
        return text
    by_value: dict[str, str] = {}
    for name, value in tv.items():
        by_value.setdefault(value.casefold(), name)
    pattern = _pattern(list(tv.values()))
    return pattern.sub(lambda m: "{" + by_value[m.group(0).casefold()] + "}", text)


def literal_leaks(template: str, variables: Mapping[str, VariableValue]) -> list[str]:
    return [
        name
        for name, value in _text_vars(variables).items()
        if re.search(rf"(?<!\w){re.escape(value)}(?!\w)", template, re.IGNORECASE)
    ]
