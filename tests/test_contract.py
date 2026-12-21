from adb_atlas.contract import Action, Secret, Selector, Target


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
