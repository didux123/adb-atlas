import json
from types import SimpleNamespace

import litellm
import pytest

from adb_atlas.ai.navigator import LiteLLMNavigator
from adb_atlas.ai.schema import (
    NavigatorError,
    NavigatorRequest,
    NavigatorResponse,
    VariableInfo,
)
from adb_atlas.testing import FakeNavigator


def make_req(**kw) -> NavigatorRequest:
    base = {
        "goal": "Envoyer à {contact}",
        "variables": [],
        "elements": ["#3 EditText"],
        "screenshot": None,
        "history": [],
        "previous_screen": None,
        "hint": None,
    }
    base.update(kw)
    return NavigatorRequest(**base)


def response_json(**kw) -> str:
    base = {
        "screen_name": "Liste",
        "screen_description": "d",
        "is_obstacle": False,
        "actions": [],
        "goal_reached": False,
    }
    base.update(kw)
    return json.dumps(base)


VALID_JSON = response_json()


def fake_resp(content: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


def patch(monkeypatch, replies, calls=None):
    it = iter(replies)

    def completion(**kw):
        if calls is not None:
            calls.append(kw)
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return fake_resp(r)

    monkeypatch.setattr(litellm, "completion", completion)


def test_retries_on_invalid_json_then_succeeds(monkeypatch):
    calls = []
    patch(monkeypatch, ["not json", VALID_JSON], calls)
    assert LiteLLMNavigator("mistral/x").decide(make_req()).screen_name == "Liste"
    assert len(calls) == 2
    retry_msg = calls[1]["messages"][-1]
    assert retry_msg["role"] == "user"
    assert "JSON" in retry_msg["content"]


def test_call_parameters(monkeypatch):
    calls = []
    patch(monkeypatch, [VALID_JSON], calls)
    LiteLLMNavigator("gemini/x", temperature=0.2).decide(make_req())
    assert calls[0]["model"] == "gemini/x"
    assert calls[0]["temperature"] == 0.2
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert calls[0]["drop_params"] is True


def test_strips_markdown_fences(monkeypatch):
    patch(monkeypatch, [f"```json\n{VALID_JSON}\n```"])
    assert LiteLLMNavigator("x").decide(make_req()).screen_name == "Liste"
    patch(monkeypatch, [f"```\n{VALID_JSON}\n```"])
    assert LiteLLMNavigator("x").decide(make_req()).screen_name == "Liste"


def test_retries_on_literal_value_leak(monkeypatch):
    leak = response_json(
        actions=[{"type": "type_text", "element_index": 3, "text_template": "Paul"}]
    )
    good = response_json(
        actions=[
            {"type": "type_text", "element_index": 3, "text_template": "{contact}"}
        ]
    )
    calls = []
    patch(monkeypatch, [leak, good], calls)
    out = LiteLLMNavigator("x").decide(
        make_req(variables=[VariableInfo(name="contact", kind="text", value="Paul")])
    )
    assert out.actions[0].text_template == "{contact}"
    assert "contact" in calls[1]["messages"][-1]["content"]


def test_gives_up_after_retries(monkeypatch):
    calls = []
    patch(monkeypatch, ["nope", "nope", "nope"], calls)
    with pytest.raises(NavigatorError):
        LiteLLMNavigator("x", max_retries=1).decide(make_req())
    assert len(calls) == 2


def test_zero_retries(monkeypatch):
    calls = []
    patch(monkeypatch, ["nope", VALID_JSON], calls)
    with pytest.raises(NavigatorError):
        LiteLLMNavigator("x", max_retries=0).decide(make_req())
    assert len(calls) == 1


def test_litellm_exception_wrapped(monkeypatch):
    boom = RuntimeError("rate limited")
    patch(monkeypatch, [boom])
    with pytest.raises(NavigatorError) as ei:
        LiteLLMNavigator("x").decide(make_req())
    assert ei.value.__cause__ is boom


def test_done_and_failed_not_allowed_in_ai_actions(monkeypatch):
    bad = response_json(actions=[{"type": "done"}])
    patch(monkeypatch, [bad, VALID_JSON])
    assert LiteLLMNavigator("x").decide(make_req()).actions == []


def test_secret_values_not_checked_as_leaks(monkeypatch):
    # secrets carry no value in the request; a template with "{code}" is fine
    ok = response_json(
        actions=[{"type": "type_text", "element_index": 3, "text_template": "{code}"}]
    )
    patch(monkeypatch, [ok])
    out = LiteLLMNavigator("x").decide(
        make_req(variables=[VariableInfo(name="code", kind="secret", value=None)])
    )
    assert out.actions[0].text_template == "{code}"


def test_fake_navigator_list_and_exhaustion():
    resp = NavigatorResponse.model_validate_json(VALID_JSON)
    fake = FakeNavigator([resp])
    req = make_req()
    assert fake.decide(req) is resp
    assert fake.requests == [req]
    with pytest.raises(AssertionError):
        fake.decide(req)


def test_fake_navigator_callable():
    resp = NavigatorResponse.model_validate_json(VALID_JSON)
    fake = FakeNavigator(lambda r: resp)
    assert fake.decide(make_req()) is resp
    assert fake.decide(make_req()) is resp
    assert len(fake.requests) == 2


def test_bad_request_falls_back_without_response_format(monkeypatch):
    err = litellm.BadRequestError("response_format unsupported", "x", "p")
    calls = []
    patch(monkeypatch, [err, VALID_JSON], calls)
    assert LiteLLMNavigator("x").decide(make_req()).screen_name == "Liste"
    assert len(calls) == 2
    assert "response_format" not in calls[1]
    assert "temperature" not in calls[1]


def test_fallback_does_not_consume_retry(monkeypatch):
    err = litellm.UnsupportedParamsError("nope", "x", "p")
    calls = []
    patch(monkeypatch, [err, "bad", VALID_JSON], calls)
    assert (
        LiteLLMNavigator("x", max_retries=1).decide(make_req()).screen_name == "Liste"
    )
    assert len(calls) == 3


def test_json_mode_off_sends_no_response_format(monkeypatch):
    calls = []
    patch(monkeypatch, [VALID_JSON], calls)
    LiteLLMNavigator("x", json_mode=False).decide(make_req())
    assert "response_format" not in calls[0]


def test_empty_content_echoed_as_placeholder(monkeypatch):
    calls = []
    patch(monkeypatch, ["", VALID_JSON], calls)
    LiteLLMNavigator("x").decide(make_req())
    assert calls[1]["messages"][-2] == {"role": "assistant", "content": "(empty)"}


def test_invalid_action_triggers_retry(monkeypatch):
    bad = response_json(actions=[{"type": "tap"}])
    calls = []
    patch(monkeypatch, [bad, VALID_JSON], calls)
    assert LiteLLMNavigator("x").decide(make_req()).actions == []
    assert len(calls) == 2


def test_rel_point_bounded():
    from pydantic import ValidationError

    from adb_atlas.ai.schema import AiAction

    with pytest.raises(ValidationError):
        AiAction(type="tap", rel_point=(1.5, 0.2))
    AiAction(type="tap", rel_point=(0.5, 0.2))


def test_unknown_screen_instance_variable_is_left_to_the_engine(monkeypatch):
    patch(monkeypatch, [response_json(screen_instance=["{nope}"])], calls := [])
    out = LiteLLMNavigator("x").decide(make_req(variables=[]))
    assert [r.template for r in out.screen_instance] == ["{nope}"]
    assert len(calls) == 1


def test_malformed_screen_instance_triggers_retry(monkeypatch):
    bad = response_json(screen_instance=["Paul"])
    good = response_json(screen_instance=["{contact}"])
    calls = []
    patch(monkeypatch, [bad, good], calls)
    out = LiteLLMNavigator("x").decide(
        make_req(variables=[VariableInfo(name="contact", kind="text", value="Paul")])
    )
    assert [r.template for r in out.screen_instance] == ["{contact}"]
    assert len(calls) == 2
    assert "Paul" in calls[1]["messages"][-1]["content"]


def test_screen_instance_may_name_a_secret_or_file(monkeypatch):
    good = response_json(screen_instance=["{code}", "{photo}"])
    patch(monkeypatch, [good])
    out = LiteLLMNavigator("x", max_retries=0).decide(
        make_req(
            variables=[
                VariableInfo(name="code", kind="secret"),
                VariableInfo(name="photo", kind="file", value="a.jpg"),
            ]
        )
    )
    assert [r.template for r in out.screen_instance] == ["{code}", "{photo}"]


def test_screen_instance_with_element_index(monkeypatch):
    good = response_json(
        screen_instance=[{"template": "{contact}", "element_index": 3}]
    )
    patch(monkeypatch, [good])
    out = LiteLLMNavigator("x", max_retries=0).decide(
        make_req(variables=[VariableInfo(name="contact", kind="text", value="Paul")])
    )
    (ref,) = out.screen_instance
    assert (ref.template, ref.element_index) == ("{contact}", 3)


# ---------------------------------------------------------------------------
# Chaîne de modèles (repli adaptatif quand un provider tombe)
# ---------------------------------------------------------------------------


def test_model_chain_falls_back_on_provider_failure(monkeypatch):
    calls = []
    patch(monkeypatch, [RuntimeError("api down"), VALID_JSON], calls)
    nav = LiteLLMNavigator("mistral/mistral-5-flash,gemini/gemini-2.5-flash")
    assert nav.decide(make_req()).screen_name == "Liste"
    assert [c["model"] for c in calls] == [
        "mistral/mistral-5-flash",
        "gemini/gemini-2.5-flash",
    ]


def test_model_chain_sticks_to_working_model(monkeypatch):
    """Une fois un repli adopté, on ne re-tape pas le provider mort à chaque
    pas : le navigator reste sur le modèle qui marche."""
    calls = []
    patch(monkeypatch, [RuntimeError("down"), VALID_JSON, VALID_JSON], calls)
    nav = LiteLLMNavigator("a/model,b/model")
    nav.decide(make_req())
    nav.decide(make_req())
    assert [c["model"] for c in calls] == ["a/model", "b/model", "b/model"]


def test_model_chain_all_fail_raises(monkeypatch):
    patch(monkeypatch, [RuntimeError("x"), RuntimeError("y")])
    nav = LiteLLMNavigator("a/model,b/model")
    with pytest.raises(NavigatorError):
        nav.decide(make_req())


def test_model_chain_no_fallback_on_bad_json(monkeypatch):
    """Le modèle a RÉPONDU (JSON invalide) : ce n'est pas une panne de
    provider, pas de repli — le retry de sortie se fait sur le même modèle."""
    calls = []
    patch(monkeypatch, ["not json", "not json"], calls)
    nav = LiteLLMNavigator("a/model,b/model")
    with pytest.raises(NavigatorError):
        nav.decide(make_req())
    assert [c["model"] for c in calls] == ["a/model", "a/model"]


def test_model_chain_resends_temperature_after_fallback(monkeypatch):
    """Le flag « provider refuse temperature » est propre à un modèle : sur le
    repli il repart à True (sinon gemini n'aurait jamais sa température)."""
    err = litellm.BadRequestError(
        "temperature is controlled by reasoning_effort", "x", "p"
    )
    calls = []

    def completion(**kw):
        calls.append(kw)
        if kw["model"] == "mistral/a":
            raise err
        return fake_resp(VALID_JSON)

    monkeypatch.setattr(litellm, "completion", completion)
    nav = LiteLLMNavigator("mistral/a,gemini/b", temperature=0.2)
    assert nav.decide(make_req()).screen_name == "Liste"
    # Le modèle A garde ses retries gratuits (sans température, puis plain)
    # avant que la chaîne n'avance ; le repli B repart AVEC la température.
    assert [c["model"] for c in calls] == ["mistral/a", "mistral/a", "mistral/a", "gemini/b"]
    assert calls[-1]["temperature"] == 0.2


def test_single_model_chain_unchanged(monkeypatch):
    calls = []
    patch(monkeypatch, [VALID_JSON], calls)
    nav = LiteLLMNavigator("mistral/x")
    nav.decide(make_req())
    assert calls[0]["model"] == "mistral/x"


def test_model_chain_resets_json_mode_after_fallback(monkeypatch):
    """Jumeau du test température : le refus du JSON mode est une bizarrerie
    du modèle mort. Scénario : A refuse response_format mais répond en plain
    (json_mode mémorisé à False), PUIS A tombe — le repli B doit retrouver
    SON mode JSON, pas rester handicapé en plain pour la vie du navigator."""
    err = litellm.BadRequestError("response_format unsupported", "x", "p")
    calls = []
    down = {"a": False}

    def completion(**kw):
        calls.append(kw)
        if kw["model"] == "a/model":
            if "response_format" in kw:
                raise err
            if down["a"]:
                raise RuntimeError("now down")
            return fake_resp(VALID_JSON)
        return fake_resp(VALID_JSON)

    monkeypatch.setattr(litellm, "completion", completion)
    nav = LiteLLMNavigator("a/model,b/model")
    nav.decide(make_req())  # A : refuse response_format → plain → OK
    assert nav.json_mode is False  # mémorisé pour A
    down["a"] = True
    assert nav.decide(make_req()).screen_name == "Liste"  # A down → repli B
    assert calls[-1]["model"] == "b/model"
    assert calls[-1]["response_format"] == {"type": "json_object"}


def test_empty_model_chain_raises():
    with pytest.raises(ValueError):
        LiteLLMNavigator("")
    with pytest.raises(ValueError):
        LiteLLMNavigator(" , , ")


def test_model_chain_dedupes_repeated_models(monkeypatch):
    """« a,a » ne doit pas re-tenter le même provider mort deux fois."""
    calls = []
    patch(monkeypatch, [RuntimeError("down"), VALID_JSON], calls)
    nav = LiteLLMNavigator("a,a,b")
    assert nav.decide(make_req()).screen_name == "Liste"
    assert [c["model"] for c in calls] == ["a", "b"]


def test_model_chain_fallback_logs_warning(monkeypatch, caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="adb_atlas.ai.navigator"):
        calls = []
        patch(monkeypatch, [RuntimeError("down"), VALID_JSON], calls)
        nav = LiteLLMNavigator("a/model,b/model")
        nav.decide(make_req())
    assert "a/model" in caplog.text and "b/model" in caplog.text


def test_model_chain_concurrent_outage_both_threads_survive(monkeypatch):
    """Panne réelle = tous les appels en vol échouent EN MÊME TEMPS. Barrière
    dans le fake : les deux threads sont prouvés en vol sur le primaire quand
    il meurt. Chaque thread doit finir sur le repli — aucun échec spurieux,
    même si la bascule a été faite par l'autre thread."""
    import threading

    barrier = threading.Barrier(2, timeout=10)
    calls = []
    lock = threading.Lock()

    def completion(**kw):
        with lock:
            calls.append(kw["model"])
        if kw["model"] == "a/model":
            barrier.wait()  # les deux threads sont en vol sur le primaire
            raise RuntimeError("primary down")
        return fake_resp(VALID_JSON)

    monkeypatch.setattr(litellm, "completion", completion)
    nav = LiteLLMNavigator("a/model,b/model")
    results = []
    errors = []

    def run():
        try:
            results.append(nav.decide(make_req()).screen_name)
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sorted(results) == ["Liste", "Liste"]
    assert calls.count("a/model") == 2
    assert calls.count("b/model") == 2


def test_model_chain_normalizes_whitespace_and_duplicates(monkeypatch):
    calls = []
    patch(monkeypatch, [RuntimeError("down"), VALID_JSON], calls)
    nav = LiteLLMNavigator("  a , a , b ")
    assert nav.models == ["a", "b"]
    assert nav.decide(make_req()).screen_name == "Liste"
    assert [c["model"] for c in calls] == ["a", "b"]
