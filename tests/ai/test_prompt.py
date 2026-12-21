import json

from adb_atlas.ai.prompt import build_messages
from adb_atlas.ai.schema import NavigatorRequest, NavigatorResponse, VariableInfo


def make_req(**kw) -> NavigatorRequest:
    base = {
        "goal": "Envoyer {message} à {contact}",
        "variables": [
            VariableInfo(name="contact", kind="text", value="Paul"),
            VariableInfo(name="photo", kind="file", value="plage.jpg (image/jpeg)"),
            VariableInfo(name="code", kind="secret", value=None),
        ],
        "elements": ["#0 EditText id=to clickable editable", "#1 Button text=Send"],
        "screenshot": None,
        "history": ["tap #3", "type_text {contact}"],
        "previous_screen": "Liste",
        "hint": None,
    }
    base.update(kw)
    return NavigatorRequest(**base)


def test_secret_value_never_in_messages():
    req = NavigatorRequest(
        goal="Code {code}",
        variables=[VariableInfo(name="code", kind="secret", value=None)],
        elements=["#0 EditText"],
        screenshot=None,
        history=[],
        previous_screen=None,
        hint=None,
    )
    assert "{code}" in json.dumps(build_messages(req, vision=True))


def test_screenshot_only_when_vision():
    req = make_req(screenshot=b"\x89PNG...")
    assert "image_url" in json.dumps(build_messages(req, vision=True))
    assert "image_url" not in json.dumps(build_messages(req, vision=False))


def test_no_image_part_without_screenshot():
    assert "image_url" not in json.dumps(build_messages(make_req(), vision=True))


def test_screenshot_is_png_data_uri():
    msgs = build_messages(make_req(screenshot=b"abc"), vision=True)
    parts = [p for m in msgs if isinstance(m["content"], list) for p in m["content"]]
    img = [p for p in parts if p["type"] == "image_url"]
    assert img[0]["image_url"]["url"] == "data:image/png;base64,YWJj"


def test_system_prompt_has_schema_and_rules():
    msgs = build_messages(make_req(), vision=False)
    assert msgs[0]["role"] == "system"
    system = msgs[0]["content"]
    assert "screen_name" in system  # JSON Schema included
    assert json.dumps(NavigatorResponse.model_json_schema()) in system
    for kw in ("push_file", "need_variable", "is_obstacle", "is_loading"):
        assert kw in system


def test_user_message_plain_text_lines():
    msgs = build_messages(make_req(hint="boucle détectée"), vision=False)
    user = msgs[-1]["content"]
    assert isinstance(user, str)
    assert "Envoyer {message} à {contact}" in user
    assert "contact (text): Paul" in user
    assert "photo (file): plage.jpg (image/jpeg)" in user
    assert "code (secret)" in user
    assert "#1 Button text=Send" in user
    assert "- type_text {contact}" in user
    assert "Liste" in user
    assert "boucle détectée" in user


def test_secret_with_value_never_in_messages():
    v = VariableInfo(name="code", kind="secret", value="s3cr3t-1234")
    assert v.value is None
    msgs = build_messages(make_req(variables=[v]), vision=True)
    assert "s3cr3t-1234" not in json.dumps(msgs)


def test_system_prompt_state_and_required_fields():
    system = build_messages(make_req(), vision=False)[0]["content"]
    for kw in (
        "already filled",
        "loop",
        "selector not found",
        "variables added",
        "text_template",
    ):
        assert kw in system


def test_system_prompt_defines_swipe_as_finger_direction():
    system = build_messages(make_req(), vision=False)[0]["content"]
    assert (
        'direction the FINGER moves: "up" scrolls content to reveal items further down'
        in system
    )


# ---- §5.10: installed apps and closed-list queries -------------------------------


def test_installed_apps_listed_and_launch_app_rule():
    msgs = build_messages(make_req(installed_apps=["com.a", "com.b"]), vision=False)
    system, user = msgs[0]["content"], msgs[1]["content"]
    assert "use `launch_app` with a package from Installed apps" in system
    assert "never search the home screen/app drawer" in system
    assert "query: query" in system  # required fields list
    assert "Installed apps" in user and "- com.a" in user and "- com.b" in user
    assert "more not shown" not in user


def test_installed_apps_unknown_suggests_query():
    user = build_messages(make_req(), vision=False)[1]["content"]
    assert "Installed apps: unknown" in user and "installed_apps" in user


def test_installed_apps_truncation_note():
    req = make_req(installed_apps=["com.a"], installed_apps_omitted=7)
    assert "7 more not shown" in build_messages(req, vision=False)[1]["content"]


def test_query_result_in_user_text():
    req = make_req(query_result={"query": "current_app", "result": {"package": "p"}})
    user = build_messages(req, vision=False)[1]["content"]
    assert "Query result" in user and '"package": "p"' in user
    assert "Query result" not in build_messages(make_req(), vision=False)[1]["content"]


def test_ai_query_action_requires_a_known_query():
    import pytest

    from adb_atlas.ai.schema import AiAction

    with pytest.raises(ValueError, match="query requires query"):
        AiAction(type="query")
    with pytest.raises(ValueError):
        AiAction(type="query", query="shell")
    assert AiAction(type="query", query="installed_apps").query == "installed_apps"


def test_prompt_says_packages_not_installed_are_refused():
    system = build_messages(make_req(), vision=False)[0]["content"]
    assert "a package not installed on the phone is refused" in system


def test_prompt_explains_screen_instance():
    system = build_messages(make_req(), vision=False)[0]["content"]
    assert '"screen_instance"' in system
    assert "screen_instance" in json.dumps(NavigatorResponse.model_json_schema())
    for example in ("profile", "email thread", "product page"):
        assert example in system  # app-agnostic examples


def test_screen_instance_defaults_to_generic():
    out = NavigatorResponse.model_validate(
        {
            "screen_name": "L",
            "screen_description": "d",
            "is_obstacle": False,
            "actions": [],
            "goal_reached": False,
        }
    )
    assert out.screen_instance == []


def test_screen_instance_refs_accept_plain_templates_and_elements():
    out = NavigatorResponse.model_validate(
        {
            "screen_name": "C",
            "screen_description": "d",
            "is_obstacle": False,
            "actions": [],
            "goal_reached": False,
            "screen_instance": ["{contact}", {"template": "{p}", "element_index": 4}],
        }
    )
    assert [(r.template, r.element_index) for r in out.screen_instance] == [
        ("{contact}", None),
        ("{p}", 4),
    ]


def test_prompt_asks_for_the_element_showing_the_instance():
    system = build_messages(make_req(), vision=False)[0]["content"]
    assert "element_index" in system and "header" in system


def test_entity_vars_are_announced_to_the_ai():
    req = make_req().model_copy(update={"entity_vars": ["contact"]})
    msgs = build_messages(req, vision=False)
    assert "Entity variables: contact" in msgs[1]["content"]
    system = msgs[0]["content"]
    assert "MUST be declared in" in system and "Entity variables" in system
    # without entity_vars the user text says nothing about them
    assert (
        "Entity variables" not in build_messages(make_req(), vision=False)[1]["content"]
    )


# ---- task 17: caller-resolvable inputs ---------------------------------------------


def test_resolvables_listed_in_prompt():
    from adb_atlas.contract import ResolvableSpec

    req = make_req(
        resolvables=[
            ResolvableSpec(name="otp_email", kind="otp_email", description="mail code"),
            ResolvableSpec(name="pwd", kind="password"),
        ]
    )
    text = build_messages(req, vision=False)[1]["content"]
    assert "otp_email (otp_email): mail code" in text
    assert "pwd (password)" in text
    system = build_messages(req, vision=False)[0]["content"]
    assert "reuse" in system.lower() and "snake_case" in system
    assert '"secret"' in system and '"options"' in system


def test_no_resolvables_section_without_resolvables():
    text = build_messages(make_req(), vision=False)[1]["content"]
    assert "Resolvable" not in text


def test_need_variable_kind_validated_in_ai_response():
    from pydantic import ValidationError

    raw = {
        "screen_name": "Code",
        "screen_description": "d",
        "is_obstacle": False,
        "actions": [
            {
                "type": "need_variable",
                "missing": {"name": "otp", "description": "d", "kind": "pigeon"},
            }
        ],
        "goal_reached": False,
    }
    import pytest

    with pytest.raises(ValidationError):
        NavigatorResponse.model_validate(raw)
    raw["actions"][0]["missing"]["kind"] = "otp_sms"
    out = NavigatorResponse.model_validate(raw)
    assert out.actions[0].missing.secret is True
