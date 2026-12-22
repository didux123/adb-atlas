"""What to ask the caller for a variable an answer uses but nobody gave (task 23)."""

from __future__ import annotations

from collections.abc import Sequence

from adb_atlas.contract import SECRET_KINDS, GenerateSpec, MissingVariable
from adb_atlas.engine.serve import Fresh, recipe_variables
from adb_atlas.recipe import RecipeStep

_DATE = {"year", "month", "day"}
_TIME = {"hour", "minute"}


def as_secret_need(need: MissingVariable, spec: GenerateSpec | None) -> MissingVariable:
    """The need, secret when its name says so (that of a secret kind: "password",
    "otp_sms"...) or when it is a password or code Atlas was allowed to create."""
    named = need.name if need.name in SECRET_KINDS else None
    generated = spec is not None and spec.secret
    if need.kind == "file" or not (named or generated):
        return need
    kind = need.kind
    if kind == "text" and named:
        kind = named
    elif kind == "text" and spec is not None and spec.kind == "password":
        kind = "password"
    return need.model_copy(update={"kind": kind, "secret": True})


def derived_need(
    name: str, steps: Sequence[RecipeStep], fresh: Fresh, screen_name: str
) -> MissingVariable:
    """The need of `name`, from the steps that use it: a file to push, a password
    field (secret), a date or time (with the format adjust reads), else a text."""
    users = [(i, s) for i, s in enumerate(steps) if name in recipe_variables([s])]
    roles = [s.field_role for _, s in users if s.field_role]
    parts = {s.adjust.part for _, s in users if s.adjust is not None}
    typed = [fresh[i][0] for i, s in users if s.type == "type_text" and i in fresh]
    kind = "text"
    if any(s.type == "push_file" for _, s in users):
        kind, what = "file", "file"
    elif any(node.password for node in typed):
        kind, what = "password", "password"
    elif parts & _DATE:
        what = "date, day/month/year" + (" hour:minute" if parts & _TIME else "")
    elif parts & _TIME:
        what = "time, hour:minute"
    else:
        what = "value"
    role = f" for {roles[0]}" if roles else ""
    return MissingVariable(
        name=name, description=f"{what}{role} (screen: {screen_name})", kind=kind
    )
