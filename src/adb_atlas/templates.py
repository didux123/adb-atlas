"""Variable templating: render `{name}` placeholders and templatize literals."""

import os
import re
from collections.abc import Mapping

from adb_atlas.contract import File, Secret, VariableValue

_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_MIN_LEN = 2


def placeholders(template: str) -> list[str]:
    """Variable names a template references, in order."""
    return _PLACEHOLDER.findall(template)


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
    """Text and Secret values (File ignored) long enough to be templatized."""
    out: dict[str, str] = {}
    for n, v in variables.items():
        raw = v.reveal() if isinstance(v, Secret) else v
        if isinstance(raw, str) and len(raw) >= _MIN_LEN:
            out[n] = raw
    return out


def _pattern(values: list[str]) -> re.Pattern[str]:
    alts = "|".join(re.escape(v) for v in sorted(values, key=len, reverse=True))
    # Existing {placeholders} come first so they are matched and left untouched.
    return re.compile(rf"\{{\w+\}}|(?<!\w)(?:{alts})(?!\w)", re.IGNORECASE)


def templatize(text: str, variables: Mapping[str, VariableValue]) -> str:
    tv = _text_vars(variables)
    if not tv:
        return text
    # longest value first, as in the pattern; first name wins for equal values
    ordered = sorted(tv.items(), key=lambda item: len(item[1]), reverse=True)
    pattern = _pattern(list(tv.values()))

    def sub(m: re.Match[str]) -> str:
        token = m.group(0)
        if _PLACEHOLDER.fullmatch(token):
            return token
        # same case rules as the pattern (casefold() disagrees on İ/ı): never raises
        for name, value in ordered:
            if re.fullmatch(re.escape(value), token, re.IGNORECASE):
                return "{" + name + "}"
        return token

    return pattern.sub(sub, text)


def literal_leaks(template: str, variables: Mapping[str, VariableValue]) -> list[str]:
    """Variables whose value is written in clear (`{message}` is not one, even
    when the value of `message` is "Message")."""
    written = _PLACEHOLDER.sub("\x00", template)
    return [
        name
        for name, value in _text_vars(variables).items()
        if re.search(rf"(?<!\w){re.escape(value)}(?!\w)", written, re.IGNORECASE)
    ]
