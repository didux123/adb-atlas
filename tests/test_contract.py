import pytest
from pydantic import ValidationError

from adb_atlas.contract import (
    Action,
    MissingVariable,
    ResolvableSpec,
    Secret,
    Selector,
    Target,
)


def test_secret_is_masked():
    s = Secret("1234")
    assert s.reveal() == "1234"
    assert "1234" not in repr(s) and "1234" not in str(s)


def test_action_json_roundtrip():
    a = Action(
        type="tap",
        target=Target(selector=Selector(resource_id="com.x:id/fab")),
        source="atlas",
    )
    assert Action.model_validate_json(a.model_dump_json()) == a


# ---- task 17: caller-resolvable inputs ---------------------------------------------


def test_missing_variable_defaults_to_plain_text():
    m = MissingVariable(name="lieu", description="où ?")
    assert m.kind == "text" and m.secret is False and m.options is None


@pytest.mark.parametrize("kind", ["otp_email", "otp_sms", "password"])
def test_otp_and_password_are_secret(kind):
    assert MissingVariable(name="c", description="d", kind=kind).secret is True
    # never downgraded: a code or a password is always secret
    assert MissingVariable(name="c", description="d", kind=kind, secret=False).secret


def test_text_may_be_declared_secret():
    assert MissingVariable(name="c", description="d", secret=True).secret is True


def test_unknown_kind_rejected():
    with pytest.raises(ValidationError):
        MissingVariable(name="c", description="d", kind="bogus")


def test_choice_options_bounds():
    ok = MissingVariable(name="c", description="d", kind="choice", options=["A", "B"])
    assert ok.options == ["A", "B"]
    with pytest.raises(ValidationError):
        MissingVariable(name="c", description="d", options=[str(i) for i in range(21)])
    with pytest.raises(ValidationError):
        MissingVariable(name="c", description="d", options=["x" * 81])


def test_missing_variable_json_roundtrip():
    m = MissingVariable(name="c", description="d", kind="otp_sms")
    assert MissingVariable.model_validate_json(m.model_dump_json()) == m


def test_resolvable_spec():
    spec = ResolvableSpec(name="otp_email", kind="otp_email", description="mail")
    assert spec.kind == "otp_email"
    assert ResolvableSpec(name="pw").kind == "text"
    with pytest.raises(ValidationError):
        ResolvableSpec(name="x", kind="nope")
    with pytest.raises(ValidationError):
        ResolvableSpec(name="not a name", kind="text")


def test_missing_variable_strips_control_chars_and_caps_description():
    m = MissingVariable(
        name="c",
        description="code\x1b]0;pwn\x07 du\r mail\x00" + "x" * 300,
        kind="choice",
        options=["Pe\x1b[31mrso", "Pro\x9b"],
    )
    assert "\x1b" not in m.description and "\r" not in m.description
    assert "\x07" not in m.description and "\x00" not in m.description
    assert len(m.description) <= 200
    assert m.options == ["Pe[31mrso", "Pro"]
