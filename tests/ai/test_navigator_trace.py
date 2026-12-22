"""Task 14: navigator call traces (last_call), LiteLLM noise, json_mode memory."""

import litellm
import pytest
from test_navigator import VALID_JSON, make_req, patch

from adb_atlas.ai.navigator import LiteLLMNavigator
from adb_atlas.ai.schema import AiCallTrace, NavigatorError, NavigatorResponse
from adb_atlas.testing import FakeNavigator


def test_suppresses_litellm_debug_banners(monkeypatch):
    monkeypatch.setattr(litellm, "suppress_debug_info", False)
    LiteLLMNavigator("mistral/x")
    assert litellm.suppress_debug_info is True


def test_last_call_records_attempts_and_response(monkeypatch):
    patch(monkeypatch, ["not json", VALID_JSON])
    nav = LiteLLMNavigator("mistral/x")
    out = nav.decide(make_req())
    trace = nav.last_call
    assert isinstance(trace, AiCallTrace)
    assert trace.model == "mistral/x"
    assert [a.raw_response for a in trace.attempts] == ["not json", VALID_JSON]
    assert trace.attempts[0].error and "JSON" in trace.attempts[0].error
    assert trace.attempts[1].error is None
    assert all(a.latency_ms >= 0 for a in trace.attempts)
    assert trace.response == out


def test_last_call_records_llm_failure(monkeypatch):
    patch(monkeypatch, [RuntimeError("rate limited")])
    nav = LiteLLMNavigator("x")
    with pytest.raises(NavigatorError):
        nav.decide(make_req())
    trace = nav.last_call
    assert trace is not None and trace.response is None
    assert len(trace.attempts) == 1
    assert trace.attempts[0].raw_response is None
    assert "rate limited" in trace.attempts[0].error


def test_last_call_is_reset_per_decide(monkeypatch):
    patch(monkeypatch, [VALID_JSON, VALID_JSON])
    nav = LiteLLMNavigator("x")
    nav.decide(make_req())
    first = nav.last_call
    nav.decide(make_req())
    assert nav.last_call is not first and len(nav.last_call.attempts) == 1


def test_bad_request_fallback_is_traced_and_remembered(monkeypatch):
    err = litellm.BadRequestError("response_format unsupported", "x", "p")
    calls = []
    patch(monkeypatch, [err, VALID_JSON, VALID_JSON], calls)
    nav = LiteLLMNavigator("x")
    nav.decide(make_req())
    assert "response_format" in calls[0] and "response_format" not in calls[1]
    assert len(nav.last_call.attempts) == 2  # the rejected call is visible
    assert "response_format unsupported" in nav.last_call.attempts[0].error
    assert nav.json_mode is False
    nav.decide(make_req())  # the second decision never pays the failing call again
    assert len(calls) == 3
    assert "response_format" not in calls[2] and "temperature" not in calls[2]


def test_json_mode_kept_when_plain_retry_also_fails(monkeypatch):
    err = litellm.BadRequestError("bad model", "x", "p")
    patch(monkeypatch, [err, litellm.BadRequestError("bad model", "x", "p")])
    nav = LiteLLMNavigator("x")
    with pytest.raises(NavigatorError):
        nav.decide(make_req())
    assert nav.json_mode is True  # the params were not the problem


def test_fake_navigator_traces():
    resp = NavigatorResponse.model_validate_json(VALID_JSON)
    fake = FakeNavigator([resp])
    fake.decide(make_req())
    assert fake.last_call.model == "fake"
    assert fake.last_call.response == resp
    assert fake.last_call.attempts[0].raw_response == resp.model_dump_json()


def test_fake_navigator_traces_errors():
    def boom(req):
        raise NavigatorError("no answer")

    fake = FakeNavigator(boom)
    with pytest.raises(NavigatorError):
        fake.decide(make_req())
    assert fake.last_call.response is None
    assert fake.last_call.attempts[0].error == "no answer"


def _no_temperature():
    # as litellm raises it for a reasoning model (HTTP 400)
    return litellm.BadRequestError(
        "MistralException - temperature is controlled by reasoning_effort for this "
        "model; omit it or use 1.0",
        "x",
        "p",
    )


def test_rejected_temperature_is_dropped_for_good(monkeypatch):
    calls = []
    # the free retry leaves the retry for an invalid answer untouched
    patch(monkeypatch, [_no_temperature(), "bad", VALID_JSON, VALID_JSON], calls)
    nav = LiteLLMNavigator("x", max_retries=1)
    nav.decide(make_req())
    assert "temperature" in calls[0]
    assert all("temperature" not in c for c in calls[1:])
    assert all("response_format" in c for c in calls)  # JSON mode is kept
    assert nav.json_mode is True
    nav.decide(make_req())
    assert len(calls) == 4 and len(nav.last_call.attempts) == 1
    assert "temperature" not in calls[3]


def test_temperature_then_json_mode_rejected(monkeypatch):
    calls = []
    other = litellm.BadRequestError("response_format unsupported", "x", "p")
    patch(monkeypatch, [_no_temperature(), other, VALID_JSON], calls)
    nav = LiteLLMNavigator("x", max_retries=0)
    nav.decide(make_req())
    assert "response_format" not in calls[2] and nav.json_mode is False


def test_temperature_rejection_is_bounded(monkeypatch):
    calls = []
    patch(monkeypatch, [_no_temperature()] * 5, calls)
    with pytest.raises(NavigatorError):
        LiteLLMNavigator("x").decide(make_req())
    assert len(calls) == 3
