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
