"""Task 21: the AI side of generated variables and the swipe cap rule."""

import json

from test_navigator import make_req, patch, response_json

from adb_atlas.ai.navigator import LiteLLMNavigator
from adb_atlas.ai.prompt import build_messages, system_prompt
from adb_atlas.ai.schema import NavigatorResponse, VariableInfo, generated_error
from adb_atlas.contract import GenerateSpec

SPECS = [
    GenerateSpec(name="username", hint="8 à 20 caractères, sans espace"),
    GenerateSpec(name="pw", kind="password"),
]


def user_text(req) -> str:
    return build_messages(req, vision=False)[1]["content"]


def test_prompt_lists_generatable_names():
    text = user_text(make_req(generatable=SPECS))
    assert "username (text): 8 à 20 caractères, sans espace" in text
    assert "- pw (password)" in text
    assert "Atlas may create" in text


def test_prompt_without_generatable_has_no_section():
    assert "Atlas may create" not in user_text(make_req())


def test_system_prompt_rules():
    prompt = system_prompt()
    assert '"generated"' in prompt
    assert "at most 3 swipes" in prompt
    assert "Never invent" in prompt


def test_response_generated_defaults_to_empty():
    resp = NavigatorResponse.model_validate_json(response_json())
    assert resp.generated == {}


def test_generated_error_rules():
    ok = NavigatorResponse.model_validate_json(
        response_json(generated={"username": "bob_42"})
    )
    assert generated_error(ok, SPECS) is None
    for bad in (
        {"pw": "x1!Aaaaa"},
        {"username": "y" * 101},
        {"username": "a\nb"},
        {"username": ""},
    ):
        resp = ok.model_copy(update={"generated": bad})
        assert generated_error(resp, SPECS) is not None, bad
    # a name the caller does not let Atlas create: ignored (task 23)
    other = ok.model_copy(update={"generated": {"nope": "x"}})
    assert generated_error(other, SPECS) is None


def test_prompt_asks_for_personal_information():
    prompt = system_prompt()
    assert "never invent it" in prompt and "day/month/year" in prompt
    assert "{birthday}" not in prompt


def test_generated_error_literal_value_in_template():
    leak = NavigatorResponse.model_validate_json(
        response_json(
            generated={"username": "bob_42"},
            actions=[
                {"type": "type_text", "element_index": 3, "text_template": "bob_42"}
            ],
        )
    )
    assert "username" in generated_error(leak, SPECS)


def test_navigator_retries_on_invalid_generated(monkeypatch):
    calls = []
    bad = response_json(generated={"pw": "Hunter2!x"})
    good = response_json(generated={"username": "bob_42"})
    patch(monkeypatch, [bad, good], calls)
    out = LiteLLMNavigator("mistral/x").decide(make_req(generatable=SPECS))
    assert out.generated == {"username": "bob_42"}
    assert len(calls) == 2 and "generated" in calls[1]["messages"][-1]["content"]


def test_generated_text_value_is_sent_back_as_a_text_variable():
    req = make_req(
        variables=[VariableInfo(name="username", kind="text", value="bob_42")],
        generatable=SPECS,
    )
    assert "username (text): bob_42" in json.dumps(user_text(req), ensure_ascii=False)


def test_prompt_refused_value_needs_both_the_need_and_the_new_value():
    prompt = " ".join(system_prompt().split())
    rule = prompt.split("If a value was refused")[1].split("Hint")[0]
    assert "need_variable with that name" in rule
    assert 'plus the new value in "generated"' in rule
