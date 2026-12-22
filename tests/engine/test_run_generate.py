"""Task 21: swipe cap, variables created by Atlas (text by the AI, password/code local)."""

import string

import pytest
from helpers import ai_tap, ai_type, idx_of, obs, obs_xml, read_fixture, resp
from test_run_lifecycle import dump_all_tables

from adb_atlas import Outcome, Secret
from adb_atlas.ai.schema import AiAction
from adb_atlas.contract import GenerateSpec, MissingVariable
from adb_atlas.engine import serve
from adb_atlas.generate import SYMBOLS, generate_code, generate_password
from adb_atlas.recipe import RecipeStep
from adb_atlas.testing import FakeNavigator

EDIT = idx_of("conversation_empty.xml", rid="compose_message_text")
SEND = idx_of("conversation_empty.xml", rid="send_message_button_icon")
GOAL = "Créer un compte"


def swipe(direction="up"):
    return AiAction(type="swipe", direction=direction)


def with_generated(r, **values):
    return r.model_copy(update={"generated": values})


def type_resp(name="username", **generated):
    r = resp("Inscription", actions=[ai_type(EDIT, "{" + name + "}"), ai_tap(SEND)])
    return with_generated(r, **generated)


def need_resp(name, kind="text", description="pseudo déjà pris"):
    return resp(
        "Inscription",
        actions=[
            AiAction(
                type="need_variable",
                missing=MissingVariable(name=name, description=description, kind=kind),
            )
        ],
    )


def requests_text(nav) -> str:
    return "\n".join(r.model_dump_json() for r in nav.requests)


# ---- A. swipe cap ---------------------------------------------------------------------


def rs(type_="swipe", **kw):
    if type_ == "swipe":
        kw.setdefault("direction", "up")
    return RecipeStep(type=type_, **kw)


def test_cap_swipes_truncates_after_third_consecutive_swipe():
    steps = [rs() for _ in range(40)] + [rs("tap", rel_point=(0.5, 0.9))]
    assert [s.type for s in serve.cap_swipes(steps)] == ["swipe"] * 3


def test_cap_swipes_counts_across_directions_and_resets():
    steps = [
        rs(),
        rs(),
        rs("tap", rel_point=(0.1, 0.1)),
        rs(direction="down"),
        rs(direction="left"),
        rs(),
        rs(),
        rs("tap", rel_point=(0.2, 0.2)),
    ]
    out = serve.cap_swipes(steps)
    assert [s.type for s in out] == ["swipe", "swipe", "tap", "swipe", "swipe", "swipe"]
    assert out[-1].direction == "up"


def test_cap_swipes_keeps_short_runs_and_cuts_right_after_the_third():
    steps = [rs(), rs(), rs("tap", rel_point=(0.5, 0.5))]
    assert serve.cap_swipes(steps) == steps
    three = [rs(), rs(), rs(), rs("tap", rel_point=(0.5, 0.5))]
    assert serve.cap_swipes(three) == three[:3]
    assert serve.cap_swipes(three[:3]) == three[:3]


def test_stored_recipe_is_capped_after_collapse(atlas_factory, store):
    # blind swipes (followed by a selector-less tap) are kept by collapse_swipes:
    # the cap still truncates them on save
    blind = [rs() for _ in range(5)] + [rs("tap", rel_point=(0.5, 0.9))]
    run = atlas_factory(FakeNavigator([])).start_run("d", GOAL, {})
    assert [s.type for s in run._stored_steps(blind)] == ["swipe"] * 3


def test_ai_answer_with_40_swipes_serves_three_then_asks_again(atlas_factory, store):
    many = resp("Date", actions=[*[swipe() for _ in range(40)], ai_tap(SEND)])
    many = many.model_copy(update={"goal_reached": True})
    nav = FakeNavigator([many, resp("Date", actions=[ai_tap(SEND)])])
    run = atlas_factory(nav).start_run("d", GOAL, {})
    served = []
    for _ in range(3):
        a = run.next_step(obs("conversation_empty.xml"))
        served.append(a.type)
        run.report(Outcome(ok=True))
    assert served == ["swipe"] * 3
    assert len(nav.requests) == 1
    a = run.next_step(obs("conversation_empty.xml"))
    assert len(nav.requests) == 2  # the AI re-observes after 3 swipes
    assert a.type == "tap"
    screen_id = store.run_steps(run.id)[0]["screen_id"]
    stored = store.get_policy(GOAL, screen_id).recipe
    assert sum(s.type == "swipe" for s in stored) <= 3


def test_truncated_answer_never_claims_the_goal(atlas_factory):
    many = resp("Date", actions=[swipe() for _ in range(10)], goal_reached=True)
    run = atlas_factory(FakeNavigator([many])).start_run("d", GOAL, {})
    run.next_step(obs("conversation_empty.xml"))
    assert run._recipe is not None and len(run._recipe.steps) == 3
    assert run._recipe.claims_goal is False


# ---- C. generators --------------------------------------------------------------------


def test_generate_password_meets_the_class_rule():
    for _ in range(200):
        pw = generate_password()
        assert len(pw) == 16
        assert any(c in string.ascii_uppercase for c in pw)
        assert any(c in string.ascii_lowercase for c in pw)
        assert any(c in string.digits for c in pw)
        assert any(c in SYMBOLS for c in pw)
        assert set(pw) <= set(string.ascii_letters + string.digits + SYMBOLS)
    assert SYMBOLS == "!@#%*-_"


def test_generate_code_is_six_digits():
    for _ in range(50):
        code = generate_code()
        assert len(code) == 6 and code.isdigit()


def test_generate_spec_validation():
    assert GenerateSpec(name="username").kind == "text"
    with pytest.raises(ValueError):
        GenerateSpec(name="bad name")
    with pytest.raises(ValueError):
        GenerateSpec(name="x", kind="email")


def test_start_run_validates_generate(atlas_factory):
    atlas = atlas_factory(FakeNavigator([]))
    with pytest.raises(ValueError, match="generate"):
        atlas.start_run("d", GOAL, {"username": "bob"}, generate=["username"])
    with pytest.raises(ValueError, match="generate"):
        atlas.start_run("d", GOAL, {}, generate=["u", GenerateSpec(name="u")])
    with pytest.raises(ValueError):
        atlas.start_run("d", GOAL, {}, generate=["not valid"])
    run = atlas.start_run(
        "d", GOAL, {}, generate=["username", GenerateSpec(name="pw", kind="password")]
    )
    assert set(run._generate_specs) == {"username", "pw"}
    assert run._generate_specs["username"].kind == "text"
    assert run.generated == {}


# ---- C. text generated by the AI ------------------------------------------------------


def test_text_value_from_generated_is_typed_and_returned(atlas_factory, store):
    nav = FakeNavigator([type_resp(username="bob_4821")])
    spec = GenerateSpec(name="username", hint="8 à 20 caractères")
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "type_text" and a.text == "bob_4821"
    assert nav.requests[0].generatable == [spec]
    gen = run.generated
    assert gen == {"username": "bob_4821"}
    gen["username"] = "changed"  # a copy
    assert run.generated == {"username": "bob_4821"}
    assert store.recent_runs()[0]["variables"] == {"username": "bob_4821"}
    # once created, the text value is sent like any text variable (not secret)
    infos = {v.name: v for v in serve.variable_infos(run._variables)}
    assert infos["username"].kind == "text" and infos["username"].value == "bob_4821"


@pytest.mark.parametrize(
    "bad",
    [
        {"pw": "Secret123!"},  # password kind: never invented by the AI
        {"username": "x" * 101},  # too long
        {"username": "bob\x1b[2J"},  # control characters
        {"username": "   "},  # empty
    ],
)
def test_invalid_generated_is_retried(atlas_factory, bad):
    good = type_resp(username="bob_1")
    nav = FakeNavigator([type_resp().model_copy(update={"generated": bad}), good])
    specs = ["username", GenerateSpec(name="pw", kind="password")]
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=specs)
    a = run.next_step(obs("conversation_empty.xml"))
    assert len(nav.requests) == 2 and "generated" in (nav.requests[1].hint or "")
    assert a.type == "type_text" and a.text == "bob_1"


def test_generated_value_of_another_name_is_ignored(atlas_factory):
    nav = FakeNavigator([type_resp(username="bob_1", other="x")])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    assert run.next_step(obs("conversation_empty.xml")).text == "bob_1"
    assert run.generated == {"username": "bob_1"} and "other" not in run._variables


def test_generated_value_written_literally_in_a_template_is_invalid(atlas_factory):
    leak = resp("Inscription", actions=[ai_type(EDIT, "bob_77"), ai_tap(SEND)])
    leak = with_generated(leak, username="bob_77")
    nav = FakeNavigator([leak, leak])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "failed" and len(nav.requests) == 2


def test_missing_text_value_asks_the_ai_once_then_asks_the_caller(atlas_factory):
    # the recipe types {username} but the AI gave no value: one more AI call with
    # hint "generate username"; still none: the normal need_variable path
    nav = FakeNavigator([type_resp(), resp("Inscription")])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    a = run.next_step(obs("conversation_empty.xml"))
    assert nav.requests[1].hint == "generate username"
    assert a.type == "need_variable" and a.missing.name == "username"


def test_missing_text_value_obtained_by_the_extra_call(atlas_factory):
    nav = FakeNavigator([type_resp(), with_generated(resp("X"), username="zoe_93")])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "type_text" and a.text == "zoe_93"
    assert run.generated == {"username": "zoe_93"}


# ---- C. password / code generated locally ---------------------------------------------


def test_password_generated_locally_never_sent_or_stored(atlas_factory, store):
    nav = FakeNavigator([type_resp("pw"), resp("Fin", goal_reached=True)])
    spec = GenerateSpec(name="pw", kind="password")
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "type_text"
    value = run.generated["pw"]
    assert isinstance(value, Secret) and a.text == value.reveal()
    assert len(value.reveal()) == 16
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    assert value.reveal() not in requests_text(nav)
    assert value.reveal() not in dump_all_tables(store.engine)
    assert store.recent_runs()[0]["variables"] == {"pw": "***"}
    secret_infos = [v for v in nav.requests[-1].variables if v.name == "pw"]
    assert secret_infos and secret_infos[0].kind == "secret"
    assert secret_infos[0].value is None


def test_code_generated_locally(atlas_factory):
    nav = FakeNavigator([type_resp("pin")])
    spec = GenerateSpec(name="pin", kind="code")
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.text.isdigit() and len(a.text) == 6
    assert isinstance(run.generated["pin"], Secret)


def test_need_variable_for_password_generates_and_asks_again(atlas_factory):
    nav = FakeNavigator([need_resp("pw", "password", "mot de passe"), type_resp("pw")])
    spec = GenerateSpec(name="pw", kind="password")
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "type_text" and a.text == run.generated["pw"].reveal()
    assert nav.requests[1].hint == "variables added"


def test_provide_wraps_a_secret_generatable(atlas_factory):
    spec = GenerateSpec(name="pw", kind="password")
    run = atlas_factory(FakeNavigator([])).start_run("d", GOAL, {}, generate=[spec])
    run.provide({"pw": "mine"})
    assert isinstance(run._variables["pw"], Secret)


# ---- C. regeneration ------------------------------------------------------------------


def test_need_again_for_a_generated_text_regenerates_it(atlas_factory, store):
    nav = FakeNavigator(
        [
            type_resp(username="bob_1"),
            need_resp("username"),  # "pseudo pris"
            type_resp(username="bob_2"),  # answer to hint "generate username"
        ]
    )
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    assert run.next_step(obs("conversation_empty.xml")).text == "bob_1"
    run.report(Outcome(ok=True))
    assert run.next_step(obs("conversation_filled.xml")).type == "tap"
    run.report(Outcome(ok=True))
    a = run.next_step(obs("conversation_empty.xml", activity="Taken"))
    assert nav.requests[2].hint == "generate username"
    assert a.type == "type_text" and a.text == "bob_2"
    assert run.generated == {"username": "bob_2"}
    assert store.recent_runs()[0]["variables"] == {"username": "bob_2"}


def test_unsolicited_generated_value_keeps_the_in_use_text(atlas_factory):
    nav = FakeNavigator([type_resp(username="bob_1"), type_resp(username="bob_9")])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    a = run.next_step(obs("conversation_empty.xml", activity="Taken"))
    assert a.text == "bob_1" and run.generated["username"] == "bob_1"
    assert run.generated_history == {"username": ["bob_1"]}


def test_generated_value_with_a_refusal_replaces_the_text(atlas_factory):
    refusal = with_generated(need_resp("username"), username="bob_2")
    nav = FakeNavigator([type_resp(username="bob_1"), refusal, type_resp()])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    a = run.next_step(obs("conversation_empty.xml", activity="Taken"))
    assert nav.requests[2].hint == "variables added"
    assert a.text == "bob_2"
    assert run.generated_history == {"username": ["bob_1", "bob_2"]}


def test_password_regeneration_is_capped(atlas_factory):
    nav = FakeNavigator(lambda req: need_resp("pw", "password", "mot de passe"))
    spec = GenerateSpec(name="pw", kind="password")
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    seen = []
    orig = run._set_generated

    def spy(name, value):
        seen.append(value.reveal())
        orig(name, value)

    run._set_generated = spy
    a = run.next_step(obs("conversation_empty.xml"))
    # first generation + 5 regenerations, then the caller is asked
    assert len(seen) == 6 and len(set(seen)) == 6
    assert a.type == "need_variable" and a.missing.name == "pw"


def test_text_regeneration_is_capped_and_keeps_the_in_use_value(atlas_factory):
    count = {"n": 0}

    def script(req):  # "username taken" with a new value, every time
        count["n"] += 1
        return with_generated(need_resp("username"), username=f"bob_{count['n']}")

    nav = FakeNavigator(script)
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    a = run.next_step(obs("conversation_empty.xml"))
    # bob_1 then 5 replacements; the 6th is refused, the in-use value kept,
    # and the caller is asked (need_variable cap)
    assert a.type == "need_variable" and a.missing.name == "username"
    assert run.generated == {"username": "bob_6"}
    assert run.generated_history["username"] == [f"bob_{n}" for n in range(1, 7)]
    assert run._variables["username"] == "bob_6"


# ---- C. replay ------------------------------------------------------------------------


def learn_signup(atlas_factory, name, spec, **generated):
    nav = FakeNavigator([type_resp(name, **generated)])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    run.finish("done")
    return run


def test_replay_generates_text_with_one_ai_call(atlas_factory, store):
    learn_signup(
        atlas_factory, "username", GenerateSpec(name="username"), username="b1"
    )
    nav = FakeNavigator([with_generated(resp("Inscription"), username="eve_5")])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "type_text" and a.source == "atlas" and a.text == "eve_5"
    assert len(nav.requests) == 1 and nav.requests[0].hint == "generate username"
    run.report(Outcome(ok=True))
    assert run.next_step(obs("conversation_filled.xml")).type == "tap"


def test_replay_generates_password_without_ai(atlas_factory):
    spec = GenerateSpec(name="pw", kind="password")
    first = learn_signup(atlas_factory, "pw", spec)
    nav = FakeNavigator([])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "type_text" and a.source == "atlas"
    assert a.text == run.generated["pw"].reveal()
    assert a.text != first.generated["pw"].reveal()
    assert nav.requests == []


def test_provided_value_replaces_a_generated_one(atlas_factory):
    nav = FakeNavigator([type_resp(username="bob_1"), type_resp(username="bob_2")])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    run.next_step(obs("conversation_empty.xml"))
    run.provide({"username": "mine"})
    assert run.generated == {} and run._variables["username"] == "mine"
    a = run.next_step(obs("conversation_empty.xml"))  # AI asked again
    assert a.text == "mine"  # the caller's value is never overwritten


def test_invalid_answer_to_generate_call_is_retried_then_caller_asked(atlas_factory):
    bad = with_generated(resp("X"), username="a\x00b")
    nav = FakeNavigator([type_resp(), bad, bad])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=["username"])
    a = run.next_step(obs("conversation_empty.xml"))
    assert len(nav.requests) == 3 and a.type == "need_variable"
    calls = run._store.ai_calls(run.id)
    assert [c["outcome"] for c in calls] == ["ok", "invalid", "invalid"]


def test_stored_recipe_with_10_swipes_serves_three_at_replay(atlas_factory, store):
    # a policy stored before the cap (e.g. the live 40-swipe year wheel)
    nav = FakeNavigator([resp("Date", actions=[ai_tap(SEND)])])
    run = atlas_factory(nav).start_run("d", GOAL, {})
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    run.finish("done")
    screen_id = store.run_steps(run.id)[0]["screen_id"]
    policy = store.get_policy(GOAL, screen_id)
    store.update_policy_recipe(policy.id, [rs() for _ in range(10)])
    assert len(store.get_policy(GOAL, screen_id).recipe) == 10

    nav = FakeNavigator([resp("Date", actions=[ai_tap(SEND)])])
    run = atlas_factory(nav).start_run("d", GOAL, {})
    served = []
    for _ in range(3):
        a = run.next_step(obs("conversation_empty.xml"))
        served.append((a.type, a.source))
        run.report(Outcome(ok=True))
    assert served == [("swipe", "atlas")] * 3
    assert nav.requests == []
    a = run.next_step(obs("conversation_empty.xml"))
    assert len(nav.requests) == 1  # the AI is asked after the 3rd swipe
    assert a.type == "tap"
    stored = store.get_policy(GOAL, screen_id).recipe
    assert sum(s.type == "swipe" for s in stored) <= 3  # re-saved capped


# ---- fix round 1: retired secrets, in-use values, history, length ---------------------


def filled_with(value: str):
    xml = read_fixture("conversation_filled.xml").replace(
        'text="Bonjour Paul"', f'text="{value}"'
    )
    assert value in xml
    return obs_xml(xml)


def test_regenerated_password_old_and_new_values_stay_masked(atlas_factory, store):
    # probe: pw typed, the field shows it, the AI says "trop faible": pw is
    # regenerated; the old value still on screen must stay masked everywhere
    spec = GenerateSpec(name="pw", kind="password")
    nav = FakeNavigator(
        [
            resp("Inscription", actions=[ai_type(EDIT, "{pw}")]),
            need_resp("pw", "password", "mot de passe trop faible"),
            resp("Inscription", actions=[ai_type(EDIT, "{pw}"), ai_tap(SEND)]),
            resp("Fin", goal_reached=True),
        ]
    )
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    a = run.next_step(obs("conversation_empty.xml"))
    old = run.generated["pw"].reveal()
    assert a.text == old
    run.report(Outcome(ok=True))
    b = run.next_step(filled_with(old))  # extend → need → regenerate → asked again
    new = run.generated["pw"].reveal()
    assert new != old and b.type == "type_text" and b.text == new
    assert [v.reveal() for v in run.generated_history["pw"]] == [old, new]
    assert [v.reveal() for v in run.retired_secrets] == [old]
    run.report(Outcome(ok=True))
    run.next_step(filled_with(new))
    run.report(Outcome(ok=True))
    run.next_step(filled_with(new))
    assert len(nav.requests) == 4
    sent, stored = requests_text(nav), dump_all_tables(store.engine)
    for value in (old, new):
        assert value not in sent and value not in stored
    assert run._redact(f"pw was {old}") == "pw was ***"


def test_provided_over_secret_stays_masked(atlas_factory):
    spec = GenerateSpec(name="pw", kind="password")
    run = atlas_factory(FakeNavigator([type_resp("pw")])).start_run(
        "d", GOAL, {}, generate=[spec]
    )
    run.next_step(obs("conversation_empty.xml"))
    old = run.generated["pw"].reveal()
    run.provide({"pw": "MyOwnPass99"})
    assert [v.reveal() for v in run.retired_secrets] == [old]
    assert run._redact(f"{old} MyOwnPass99") == "*** ***"
    assert run.generated == {} and len(run.generated_history["pw"]) == 1


def test_password_typed_elsewhere_is_never_regenerated(atlas_factory):
    spec = GenerateSpec(name="pw", kind="password")
    nav = FakeNavigator([type_resp("pw"), need_resp("pw", "password", "mot de passe")])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    run.next_step(obs("conversation_empty.xml"))
    first = run.generated["pw"]
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    a = run.next_step(obs("conversation_empty.xml", activity="Login"))
    assert a.type == "need_variable" and a.missing.name == "pw"
    assert run.generated["pw"] is first and len(run.generated_history["pw"]) == 1


def test_need_for_a_provided_value_goes_to_the_caller(atlas_factory):
    spec = GenerateSpec(name="pw", kind="password")
    nav = FakeNavigator([need_resp("pw", "password", "mot de passe")])
    run = atlas_factory(nav).start_run("d", GOAL, {}, generate=[spec])
    run.provide({"pw": "Mine123!"})
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "need_variable" and run.generated == {}


@pytest.mark.parametrize(
    ("kind", "length", "hint", "expected"),
    [
        ("password", 12, "", 12),
        ("password", None, "12", 12),
        ("password", None, "8-12 caractères", 12),
        ("password", None, "entre 8 à 20", 20),
        ("password", None, "", 16),
        ("password", 3, "", 6),
        ("password", None, "200", 64),
        ("code", None, "4", 4),
        ("code", 2, "", 4),
        ("code", None, "", 6),
        ("code", 30, "", 12),
    ],
)
def test_generated_length(kind, length, hint, expected):
    from adb_atlas.generate import generated_length

    spec = GenerateSpec(name="x", kind=kind, length=length, hint=hint)
    assert generated_length(spec) == expected


def test_password_length_from_hint_keeps_the_class_rule(atlas_factory):
    spec = GenerateSpec.parse("pw:password:12")
    assert spec.kind == "password" and spec.hint == "12"
    run = atlas_factory(FakeNavigator([type_resp("pw")])).start_run(
        "d", GOAL, {}, generate=[spec]
    )
    a = run.next_step(obs("conversation_empty.xml"))
    assert len(a.text) == 12
    assert any(c in SYMBOLS for c in a.text) and any(c.isdigit() for c in a.text)
    assert len(generate_password(6)) == 6


def test_code_length_from_spec(atlas_factory):
    spec = GenerateSpec(name="pin", kind="code", length=4)
    run = atlas_factory(FakeNavigator([type_resp("pin")])).start_run(
        "d", GOAL, {}, generate=[spec]
    )
    a = run.next_step(obs("conversation_empty.xml"))
    assert len(a.text) == 4 and a.text.isdigit()
