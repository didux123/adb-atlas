"""Task 17: caller-resolvable inputs (codes by email/SMS, passwords, choices)."""

from datetime import timedelta

import pytest
from helpers import ai_tap, ai_type, idx_of, obs, resp
from sqlalchemy import select
from test_run_lifecycle import dump_all_tables

from adb_atlas import Outcome, Secret
from adb_atlas.ai.schema import AiAction
from adb_atlas.contract import MissingVariable, ResolvableSpec
from adb_atlas.knowledge.models import Run as RunRow
from adb_atlas.testing import FakeNavigator

EDIT = idx_of("conversation_empty.xml", rid="compose_message_text")
SEND = idx_of("conversation_empty.xml", rid="send_message_button_icon")
GOAL = "Valider le code de connexion"
OTP = ResolvableSpec(name="otp_email", kind="otp_email", description="code du mail")
CODE_1, CODE_2 = "482913", "771046"


def need(name="otp_email", kind="otp_email", description="code reçu par email", **kw):
    return resp(
        "Saisie du code",
        actions=[
            AiAction(
                type="need_variable",
                missing=MissingVariable(
                    name=name, description=description, kind=kind, **kw
                ),
            )
        ],
    )


def code_resp(name="otp_email"):
    return resp(
        "Saisie du code", actions=[ai_type(EDIT, "{" + name + "}"), ai_tap(SEND)]
    )


def learn(atlas_factory, store):
    """Run 1: the AI asks for the code, the caller provides it, the recipe is learned."""
    nav = FakeNavigator([need(), code_resp()])
    run = atlas_factory(nav).start_run("d", GOAL, {}, resolvables=[OTP])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "need_variable"
    assert a.missing.name == "otp_email" and a.missing.kind == "otp_email"
    assert a.missing.secret is True
    assert nav.requests[0].resolvables == [OTP]
    run.provide({"otp_email": CODE_1})  # plain str: wrapped as a Secret
    t = run.next_step(obs("conversation_empty.xml"))
    assert t.type == "type_text" and t.text == CODE_1
    run.report(Outcome(ok=True))
    tap = run.next_step(obs("conversation_filled.xml"))
    assert tap.type == "tap"
    run.report(Outcome(ok=True))
    run.finish("done")
    return run, nav


def test_learned_type_text_step_stores_the_need(atlas_factory, store):
    run, _ = learn(atlas_factory, store)
    screen_id = store.run_steps(run.id)[0]["screen_id"]
    policy = store.get_policy(GOAL, screen_id)
    step = policy.recipe[0]
    assert step.type == "type_text" and step.text_template == "{otp_email}"
    assert step.need == MissingVariable(
        name="otp_email", description="code reçu par email", kind="otp_email"
    )
    assert step.need.secret is True


def test_replay_emits_stored_need_and_resumes_without_ai(atlas_factory, store):
    learn(atlas_factory, store)
    nav = FakeNavigator([])  # any AI call fails the test
    run = atlas_factory(nav).start_run("d", GOAL, {})
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.type == "need_variable" and a.source == "atlas"
    assert a.missing.name == "otp_email" and a.missing.kind == "otp_email"
    assert a.missing.description == "code reçu par email" and a.missing.secret
    run.provide({"otp_email": CODE_2})
    t = run.next_step(obs("conversation_empty.xml"))
    assert t.type == "type_text" and t.text == CODE_2 and t.source == "atlas"
    run.report(Outcome(ok=True))
    tap = run.next_step(obs("conversation_filled.xml"))
    assert tap.type == "tap"
    assert nav.requests == []


def test_otp_value_never_stored(atlas_factory, store):
    learn(atlas_factory, store)
    run = atlas_factory(FakeNavigator([])).start_run("d", GOAL, {})
    run.next_step(obs("conversation_empty.xml"))
    run.provide({"otp_email": CODE_2})
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    dump = dump_all_tables(store.engine)
    assert CODE_1 not in dump and CODE_2 not in dump
    assert store.recent_runs()[0]["variables"] == {"otp_email": "***"}


def test_provide_wraps_secret_need(atlas_factory):
    run = atlas_factory(FakeNavigator([need(name="sms", kind="otp_sms")])).start_run(
        "d", GOAL, {}
    )
    run.next_step(obs("conversation_empty.xml"))
    run.provide({"sms": "1234"})
    assert isinstance(run._variables["sms"], Secret)


def test_provide_wraps_secret_text_need(atlas_factory):
    nav = FakeNavigator([need(name="token", kind="text", secret=True)])
    run = atlas_factory(nav).start_run("d", GOAL, {})
    run.next_step(obs("conversation_empty.xml"))
    run.provide({"token": "abcd"})
    assert isinstance(run._variables["token"], Secret)


def test_provide_wraps_secret_resolvable_without_need(atlas_factory):
    spec = ResolvableSpec(name="pwd", kind="password")
    run = atlas_factory(FakeNavigator([])).start_run("d", GOAL, {}, resolvables=[spec])
    run.provide({"pwd": "hunter22"})
    assert isinstance(run._variables["pwd"], Secret)


def test_provide_keeps_plain_text_and_choice(atlas_factory):
    nav = FakeNavigator([need(name="compte", kind="choice", options=["Perso", "Pro"])])
    run = atlas_factory(nav).start_run("d", GOAL, {})
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.missing.options == ["Perso", "Pro"] and not a.missing.secret
    run.provide({"compte": "Pro"})
    assert run._variables["compte"] == "Pro"


def test_resolvables_already_given_not_listed(atlas_factory):
    nav = FakeNavigator([code_resp()])
    other = ResolvableSpec(name="otp_sms", kind="otp_sms")
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"otp_email": Secret("1")}, resolvables=[OTP, other]
    )
    run.next_step(obs("conversation_empty.xml"))
    assert [r.name for r in nav.requests[0].resolvables] == ["otp_sms"]


def test_replay_without_stored_need_uses_resolvable_metadata(atlas_factory, store):
    # a recipe learned with the variable given upfront (no need_variable)
    nav = FakeNavigator([code_resp()])
    run = atlas_factory(nav).start_run("d", GOAL, {"otp_email": Secret(CODE_1)})
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    run.finish("done")
    run2 = atlas_factory(FakeNavigator([])).start_run("d", GOAL, {}, resolvables=[OTP])
    a = run2.next_step(obs("conversation_empty.xml"))
    assert a.type == "need_variable" and a.missing.kind == "otp_email"
    assert a.missing.description == "code du mail" and a.missing.secret


def test_start_run_rejects_duplicate_resolvables(atlas_factory):
    atlas = atlas_factory(FakeNavigator([]))
    with pytest.raises(ValueError, match="resolvable"):
        atlas.start_run("d", GOAL, {}, resolvables=[OTP, OTP])


# ---- per-run timeout -----------------------------------------------------------------


def _timeout_s(store, run_id):
    with store._sessions() as s:
        return s.scalar(select(RunRow.timeout_s).where(RunRow.id == run_id))


def test_start_run_stores_timeout(atlas_factory, store):
    atlas = atlas_factory(FakeNavigator([]))
    run = atlas.start_run("d", GOAL, {}, timeout=timedelta(hours=2))
    assert _timeout_s(store, run.id) == 7200
    assert _timeout_s(store, atlas.start_run("d", GOAL, {}).id) is None


def test_start_run_rejects_non_positive_timeout(atlas_factory):
    with pytest.raises(ValueError, match="timeout"):
        atlas_factory(FakeNavigator([])).start_run("d", GOAL, {}, timeout=timedelta(0))


def test_need_not_provided_drops_the_replayed_recipe(atlas_factory, store):
    learn(atlas_factory, store)
    nav = FakeNavigator([])
    run = atlas_factory(nav).start_run("d", GOAL, {})
    assert run.next_step(obs("conversation_empty.xml")).type == "need_variable"
    # next_step without provide(): the recipe is re-evaluated (asked again)
    again = run.next_step(obs("conversation_empty.xml"))
    assert again.type == "need_variable" and run._need_resume == "otp_email"
    run.provide({"other": "x"})  # not the variable asked: back to the AI path
    assert run._recipe is None and nav.requests == []


# ---- fix round 1 -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "timeout", [timedelta.max, timedelta(days=7, seconds=1), timedelta(days=36500)]
)
def test_start_run_rejects_timeout_over_7_days(atlas_factory, timeout):
    atlas = atlas_factory(FakeNavigator([]))
    with pytest.raises(ValueError, match="timeout"):
        atlas.start_run("d", GOAL, {}, timeout=timeout)
    atlas.start_run("d", GOAL, {})  # nothing stored: later runs still start


def test_start_run_accepts_7_days(atlas_factory, store):
    run = atlas_factory(FakeNavigator([])).start_run(
        "d", GOAL, {}, timeout=timedelta(days=7)
    )
    assert _timeout_s(store, run.id) == 7 * 86400


def test_resolvable_secrecy_wins_over_ai_text_kind(atlas_factory, store):
    pwd = ResolvableSpec(name="pwd", kind="password")
    nav = FakeNavigator(
        [need(name="pwd", kind="text", description="mot de passe"), code_resp("pwd")]
    )
    run = atlas_factory(nav).start_run("d", GOAL, {}, resolvables=[pwd])
    a = run.next_step(obs("conversation_empty.xml"))
    assert a.missing.kind == "password" and a.missing.secret is True
    run.provide({"pwd": "hunter2secret"})
    assert isinstance(run._variables["pwd"], Secret)
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    run.finish("done")
    screen_id = store.run_steps(run.id)[0]["screen_id"]
    step = store.get_policy(GOAL, screen_id).recipe[0]
    assert step.need.kind == "password" and step.need.secret is True
    # replay with a run that declares the resolvable as plain text: stored wins
    run2 = atlas_factory(FakeNavigator([])).start_run("d", GOAL, {})
    b = run2.next_step(obs("conversation_empty.xml"))
    assert b.missing.secret is True
    assert "hunter2secret" not in dump_all_tables(store.engine)


def test_stored_text_need_merged_with_secret_resolvable(atlas_factory, store):
    # learned without resolvables (non-secret text need), replayed with one
    nav = FakeNavigator([need(name="pwd", kind="text"), code_resp("pwd")])
    run = atlas_factory(nav).start_run("d", GOAL, {})
    run.next_step(obs("conversation_empty.xml"))
    run.provide({"pwd": "plainvalue"})
    run.next_step(obs("conversation_empty.xml"))
    run.report(Outcome(ok=True))
    run.next_step(obs("conversation_filled.xml"))
    run.report(Outcome(ok=True))
    run.finish("done")
    spec = ResolvableSpec(name="pwd", kind="password")
    run2 = atlas_factory(FakeNavigator([])).start_run("d", GOAL, {}, resolvables=[spec])
    b = run2.next_step(obs("conversation_empty.xml"))
    assert b.missing.kind == "password" and b.missing.secret is True
