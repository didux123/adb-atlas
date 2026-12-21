"""Task 14: every navigator call is stored in ai_calls (redacted, no screenshot)."""

import json
from types import SimpleNamespace

import litellm
from helpers import ai_tap, idx_of, obs, png, resp

from adb_atlas import Outcome, Secret
from adb_atlas.ai.navigator import LiteLLMNavigator
from adb_atlas.ai.schema import NavigatorError
from adb_atlas.testing import FakeNavigator

GOAL = "Envoyer {message} à {contact}"
FAB = idx_of("messages_list_3.xml", rid="start_chat_fab")
VARS = {"contact": "Paul", "message": "Salut"}


def test_ok_call_stored_with_request_summary(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    run.next_step(obs("messages_list_3.xml", screenshot=png()))
    rows = store.ai_calls(run.id)
    assert len(rows) == 1
    r = rows[0]
    assert r["outcome"] == "ok" and r["error"] is None
    assert r["step_idx"] == store.run_steps(run.id)[0]["idx"] == 0
    assert r["model"] == "fake" and r["hint"] is None
    assert r["response"]["screen_name"] == "Liste"
    assert r["attempts"][0]["raw_response"]
    assert r["total_latency_ms"] >= 0
    req = r["request"]
    assert req["goal"] == GOAL and req["has_screenshot"] is True
    assert "screenshot" not in req
    assert {"name": "contact", "kind": "text", "value": "Paul"} in req["variables"]
    assert any("start_chat_fab" in line for line in req["elements"])
    assert req["history"] == [] and req["previous_screen"] is None
    assert "installed_apps_count" in req and "query_result" in req


def test_invalid_answer_then_retry_gives_two_rows(atlas_factory, store):
    nav = FakeNavigator(
        [resp("Liste", actions=[ai_tap(99999)]), resp("Liste", actions=[ai_tap(FAB)])]
    )
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "tap"
    rows = store.ai_calls(run.id)
    assert [r["outcome"] for r in rows] == ["invalid", "ok"]
    assert "invalid element index" in rows[0]["error"]
    assert rows[1]["hint"] == "invalid element index"
    assert [r["step_idx"] for r in rows] == [0, 0]


def test_navigator_error_stored(atlas_factory, store):
    def boom(req):
        raise NavigatorError("LLM call failed: quota")

    run = atlas_factory(FakeNavigator(boom)).start_run("d", GOAL, VARS)
    a = run.next_step(obs("messages_list_3.xml"))
    assert a.type == "failed"
    (r,) = store.ai_calls(run.id)
    assert r["outcome"] == "error" and r["response"] is None
    assert "quota" in r["error"] and "quota" in r["attempts"][0]["error"]
    assert r["step_idx"] == 0


def test_navigator_without_trace_still_logged(atlas_factory, store):
    class Bare:
        def decide(self, req):
            return resp("Liste", actions=[ai_tap(FAB)])

    run = atlas_factory(Bare()).start_run("d", GOAL, VARS)
    run.next_step(obs("messages_list_3.xml"))
    (r,) = store.ai_calls(run.id)
    assert r["outcome"] == "ok" and r["attempts"] == [] and r["model"] is None


def test_secret_never_stored_in_ai_calls(atlas_factory, store, monkeypatch):
    secret = "hunter22"
    leaky = json.dumps(
        {
            "screen_name": "Liste",
            "screen_description": f"the code is {secret}",
            "is_obstacle": False,
            "actions": [{"type": "tap", "element_index": FAB}],
            "goal_reached": False,
        }
    )
    replies = iter([f"not json {secret}", leaky, leaky])

    def completion(**kw):
        content = next(replies)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )

    monkeypatch.setattr(litellm, "completion", completion)
    atlas = atlas_factory(LiteLLMNavigator("mistral/x"))
    run = atlas.start_run(
        "d", "Code {code} à {contact}", {"code": Secret(secret), "contact": "Paul"}
    )
    run.next_step(obs("messages_list_3.xml"))
    run.report(Outcome(ok=False, error=f"tap refused {secret}"))  # → hint
    run.next_step(obs("messages_list_3.xml"))
    rows = store.ai_calls(run.id)
    assert len(rows) == 2
    dumped = json.dumps(rows)
    assert secret not in dumped
    assert "***" in rows[0]["attempts"][0]["raw_response"]
    assert "***" in rows[0]["response"]["screen_description"]
    assert "***" in rows[1]["hint"]
    assert {"name": "code", "kind": "secret", "value": None} in rows[0]["request"][
        "variables"
    ]


def test_long_raw_response_truncated(atlas_factory, store, monkeypatch):
    huge = "x" * 50_000
    valid = json.dumps(
        {
            "screen_name": "Liste",
            "screen_description": "d",
            "is_obstacle": False,
            "actions": [{"type": "tap", "element_index": FAB}],
            "goal_reached": False,
        }
    )
    replies = iter([huge, valid])
    monkeypatch.setattr(
        litellm,
        "completion",
        lambda **kw: SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=next(replies)))]
        ),
    )
    run = atlas_factory(LiteLLMNavigator("x")).start_run("d", GOAL, VARS)
    run.next_step(obs("messages_list_3.xml"))
    (r,) = store.ai_calls(run.id)
    first = r["attempts"][0]
    assert len(first["raw_response"]) <= 20_000 + 20
    assert len(first["error"]) <= 2_000 + 20


def test_run_lists_ai_call_summaries_for_the_cli(atlas_factory, store):
    nav = FakeNavigator([resp("Liste", actions=[ai_tap(FAB)])])
    run = atlas_factory(nav).start_run("d", GOAL, VARS)
    run.next_step(obs("messages_list_3.xml"))
    lines = run.pop_ai_calls()
    assert len(lines) == 1 and "ok" in lines[0] and "ms" in lines[0]
    assert run.pop_ai_calls() == []
