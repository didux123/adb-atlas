"""Task 16 (C): secrets an AI may echo never reach the atlas; the AI log is
best-effort; a stale navigator trace is never logged."""

import json
import logging

from helpers import ai_tap, idx_of, obs, resp

from adb_atlas import Outcome, Secret
from adb_atlas.ai.schema import AiAttempt, AiCallTrace
from adb_atlas.engine import ai_log
from adb_atlas.engine.serve import secret_redactor
from adb_atlas.testing import FakeNavigator

LIST = "messages_list_3.xml"
FAB = idx_of(LIST, rid="start_chat_fab")
SECRET = "hunter22"
GOAL = "Code {code} à {contact}"
VARS = {"code": Secret(SECRET), "contact": "Paul"}


def test_echoed_secret_never_stored_in_screens_steps_or_hints(atlas_factory, store):
    nav = FakeNavigator(
        [
            resp(
                f"Code {SECRET}",
                actions=[ai_tap(FAB)],
                description=f"shows {SECRET}",
            ),
            resp("Liste", impossible_reason=f"wrong code {SECRET}"),
        ]
    )
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    a = run.next_step(obs(LIST))
    run.report(Outcome(ok=False, error=f"tap refused {SECRET}"))
    end = run.next_step(obs(LIST))
    assert end.type == "failed"
    screen = store.get_screen(a.screen_id)
    assert SECRET not in screen.name and SECRET not in screen.description
    steps = store.run_steps(run.id)
    dumped = json.dumps(steps)
    assert SECRET not in dumped
    assert "***" in steps[0]["outcome_error"] and "***" in steps[-1]["action"]["reason"]
    assert SECRET not in (nav.requests[1].hint or "")  # the fail hint
    assert "***" in nav.requests[1].hint
    assert SECRET not in json.dumps(store.ai_calls(run.id))


def test_navigator_error_text_redacted_in_the_step_reason(atlas_factory, store):
    from adb_atlas.ai.schema import NavigatorError

    def boom(req):
        raise NavigatorError(f"LLM said {SECRET}")

    run = atlas_factory(FakeNavigator(boom)).start_run("d", GOAL, VARS)
    a = run.next_step(obs(LIST))
    assert a.type == "failed"
    assert SECRET not in json.dumps(store.run_steps(run.id))


def test_redactor_matches_json_escaped_forms():
    tricky = 'p"w\\d'
    redact = secret_redactor({"s": Secret(tricky), "u": Secret("pässwörd")})
    dumped = json.dumps({"a": f"x {tricky} y", "b": "pässwörd"})  # ascii-escaped
    assert tricky not in redact(dumped)
    assert json.dumps(tricky)[1:-1] not in redact(dumped)
    assert "p\\u00e4ssw\\u00f6rd" not in redact(dumped)
    raw = json.dumps({"b": "pässwörd"}, ensure_ascii=False)
    assert "pässwörd" not in redact(raw)


def test_ai_calls_write_failure_never_changes_the_run(
    atlas_factory, store, monkeypatch, caplog
):
    def broken(*a, **kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "add_ai_call", broken)
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    with caplog.at_level(logging.WARNING):
        a = run.next_step(obs(LIST))
    assert (a.type, a.source) == ("tap", "ai") and run.status == "running"
    assert "ai_calls write failed" in caplog.text
    assert run.pop_ai_calls()  # the CLI summary still exists


def test_ai_call_row_strips_nul_characters():
    from adb_atlas.ai.schema import NavigatorRequest

    req = NavigatorRequest(goal="G\x00", variables=[], elements=["#1 a\x00b"])
    trace = AiCallTrace(attempts=[AiAttempt(raw_response="r\x00aw", error="e\x00")])
    row = ai_log.ai_call_row(
        req=req,
        trace=trace,
        resp=resp("N\x00m"),
        outcome="ok",
        error="x\x00",
        step_idx=0,
        model="m\x00",
        latency_ms=1,
        redact=None,
    )
    assert "\x00" not in json.dumps(row, ensure_ascii=False)
    assert "\\u0000" not in json.dumps(row)


def test_stale_navigator_trace_is_never_logged(atlas_factory, store):
    class Forgetful(FakeNavigator):
        def decide(self, req):  # never sets last_call itself
            self.requests.append(req)
            return self._next(req)

    nav = Forgetful([resp("Liste", actions=[ai_tap(FAB)])])
    nav.last_call = AiCallTrace(model="stale", attempts=[AiAttempt(raw_response="old")])
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    run.next_step(obs(LIST))
    (row,) = store.ai_calls(run.id)
    assert row["attempts"] == [] and row["model"] == "fake"
    assert nav.last_call is None
