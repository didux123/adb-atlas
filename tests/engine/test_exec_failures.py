"""Task 14 C: the same action failing to execute 3 times in a row ends the run."""

from helpers import ai_tap, idx_of, obs, resp

from adb_atlas import Outcome, Secret
from adb_atlas.ai.schema import AiAction
from adb_atlas.testing import FakeNavigator

GOAL = "Ouvrir {contact}"
FAB = idx_of("messages_list_3.xml", rid="start_chat_fab")
LIST = "messages_list_3.xml"
INJECT = (
    "java.lang.SecurityException: Injecting to another application requires "
    "INJECT_EVENTS permission"
)


def same_tap(req):
    return resp("Liste", actions=[ai_tap(FAB)])


def test_three_identical_failures_end_the_run(atlas_factory, store):
    nav = FakeNavigator(same_tap)
    run = atlas_factory(nav, max_steps=30).start_run("d", GOAL, {"contact": "P"})
    for _ in range(3):
        a = run.next_step(obs(LIST))
        assert a.type == "tap"
        run.report(Outcome(ok=False, error=INJECT))
    end = run.next_step(obs(LIST))
    assert end.type == "failed" and run.status == "failed"
    assert end.reason.startswith("execution keeps failing: ")
    assert end.reason == f"execution keeps failing: {INJECT[:120]}"
    assert len(nav.requests) == 3
    assert store.recent_runs()[0]["status"] == "failed"


def test_success_in_between_resets_the_count(atlas_factory):
    nav = FakeNavigator(same_tap)
    run = atlas_factory(nav).start_run("d", GOAL, {"contact": "P"})
    for ok in (False, False, True, False, False):
        a = run.next_step(obs(LIST))
        assert a.type == "tap"
        run.report(Outcome(ok=ok, error=None if ok else "boom"))
    assert run.status == "running"
    assert run.next_step(obs(LIST)).type != "failed"


def test_different_actions_do_not_add_up(atlas_factory):
    answers = iter(
        [
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Liste", actions=[AiAction(type="back")]),
            resp("Liste", actions=[ai_tap(FAB)]),
            resp("Liste", actions=[AiAction(type="back")]),
        ]
    )
    nav = FakeNavigator(lambda req: next(answers))
    run = atlas_factory(nav).start_run("d", GOAL, {"contact": "P"})
    for _ in range(4):
        run.next_step(obs(LIST))
        run.report(Outcome(ok=False, error="boom"))
    assert run.status == "running"
    assert run.next_step(obs(LIST)).type != "failed"


def test_stuck_reason_has_secrets_masked(atlas_factory):
    nav = FakeNavigator(same_tap)
    run = atlas_factory(nav).start_run(
        "d", GOAL, {"contact": "P", "code": Secret("s3cr3t")}
    )
    for _ in range(3):
        run.next_step(obs(LIST))
        run.report(Outcome(ok=False, error="refused s3cr3t"))
    end = run.next_step(obs(LIST))
    assert end.type == "failed" and "s3cr3t" not in end.reason
