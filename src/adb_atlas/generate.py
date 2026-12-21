"""Values Atlas creates itself (task 21): local passwords and codes, and the rules
an AI-written text value must follow."""

import re
import secrets
import string
import unicodedata
from typing import Any

# a symbol set every sign-up form accepts
SYMBOLS = "!@#%*-_"
PASSWORD_LENGTH = 16
CODE_LENGTH = 6
MAX_GENERATED_LEN = 100
# replacements of one generated value per run ("username taken"...), then the
# caller is asked like for any missing variable
MAX_REGENERATIONS = 5
# length bounds of a generated value, by kind (the character-class rule needs 4)
LENGTH_BOUNDS = {"password": (6, 64), "code": (4, 12)}
DEFAULT_LENGTH = {"password": PASSWORD_LENGTH, "code": CODE_LENGTH}
_RANGE = re.compile(r"(\d+)\s*(?:-|–|à|a|to)\s*(\d+)", re.IGNORECASE)
_NUMBER = re.compile(r"\d+")
_CLASSES = (string.ascii_uppercase, string.ascii_lowercase, string.digits, SYMBOLS)


def generate_password(length: int = PASSWORD_LENGTH) -> str:
    """Random password: at least one upper, lower, digit and symbol (SYMBOLS)."""
    if length < len(_CLASSES):
        raise ValueError(f"length must be at least {len(_CLASSES)}")
    alphabet = "".join(_CLASSES)
    chars = [secrets.choice(cls) for cls in _CLASSES]
    chars += [secrets.choice(alphabet) for _ in range(length - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def generate_code(length: int = CODE_LENGTH) -> str:
    """Random numeric code (e.g. a PIN to choose)."""
    return "".join(secrets.choice(string.digits) for _ in range(length))


def text_value_problem(value: str) -> str | None:
    """Why an AI-written value is refused (None: valid): printable, not blank,
    at most MAX_GENERATED_LEN characters."""
    if not value.strip():
        return "is empty"
    if len(value) > MAX_GENERATED_LEN:
        return f"is longer than {MAX_GENERATED_LEN} characters"
    if any(unicodedata.category(ch)[0] == "C" or ch in "\u2028\u2029" for ch in value):
        return "contains control characters"
    return None


def generated_length(spec: Any) -> int:
    """Length of a password/code: `spec.length`, else a number of the hint ("12")
    or the max of a range ("8-12", "8 à 12"), else the default; clamped to the
    kind's bounds (password 6-64, code 4-12)."""
    kind = spec.kind
    low, high = LENGTH_BOUNDS[kind]
    size = spec.length
    if size is None and spec.hint:
        found = _RANGE.search(spec.hint)
        if found:
            size = max(int(found.group(1)), int(found.group(2)))
        else:
            number = _NUMBER.search(spec.hint)
            size = int(number.group(0)) if number else None
    if size is None:
        size = DEFAULT_LENGTH[kind]
    return min(max(size, low), high)
