"""Task 14: the run page shows the AI calls, interleaved with the steps, escaped."""

import pytest
from fastapi.testclient import TestClient

from adb_atlas.web.app import create_app


@pytest.fixture
def client(seeded_store):
    return TestClient(create_app(seeded_store), base_url="http://127.0.0.1:8765")


def _first_run(store):
    return store.recent_runs()[-1]  # the run that asked the AI


def test_run_page_shows_ai_calls(client, seeded_store):
    run = _first_run(seeded_store)
    calls = seeded_store.ai_calls(run["id"])
    assert calls  # the seeded run consulted the FakeNavigator
    r = client.get(f"/runs/{run['id']}")
    assert r.status_code == 200
    assert "Appel IA" in r.text and "fake" in r.text
    assert "<details" in r.text and "Liste" in r.text
    assert "top secret" not in r.text
    # interleaved: the first AI call comes before the step it led to
    assert r.text.index('id="ai-') < r.text.index('class="step"')


def test_ai_call_text_is_escaped(client, seeded_store):
    run = _first_run(seeded_store)
    seeded_store.add_ai_call(
        run["id"],
        step_idx=None,
        model="<b>m</b>",
        hint="<i>hint</i>",
        request={"goal": "G", "elements": ["#1 <script>x</script>"]},
        attempts=[
            {
                "raw_response": "<script>alert(1)</script>",
                "error": "<u>e</u>",
                "latency_ms": 3,
            }
        ],
        response=None,
        outcome="error",
        error="<s>boom</s>",
        total_latency_ms=3,
    )
    r = client.get(f"/runs/{run['id']}")
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text
    for raw in ("<b>m</b>", "<i>hint</i>", "<u>e</u>", "<s>boom</s>", "<script>x"):
        assert raw not in r.text


def test_index_and_runs_show_ai_call_counts(client, seeded_store):
    run = _first_run(seeded_store)
    n = len(seeded_store.ai_calls(run["id"]))
    for page in ("/", "/runs"):
        text = client.get(page).text
        assert f'href="/runs/{run["id"]}#ai"' in text
        assert f"{n} appel" in text


def test_event_stream_emits_after_ai_call(seeded_store):
    import asyncio

    from adb_atlas.web.live import event_stream

    async def go():
        gen = event_stream(seeded_store, poll_interval=0.05)
        task = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0.2)
        assert not task.done()
        seeded_store.add_ai_call(
            _first_run(seeded_store)["id"],
            request={},
            attempts=[],
            outcome="ok",
        )
        ev = await asyncio.wait_for(task, 3)
        await gen.aclose()
        return ev

    assert asyncio.run(go()) == {"type": "change"}


def test_ai_call_shows_screen_instance(client, seeded_store):
    run = _first_run(seeded_store)
    seeded_store.add_ai_call(
        run["id"],
        step_idx=None,
        model="m",
        hint=None,
        request={"goal": "G"},
        attempts=[],
        response={
            "screen_name": "Conversation",
            "actions": [],
            "goal_reached": False,
            "screen_instance": [
                {"template": "{contact}", "element_index": 7},
                {"template": "{other}", "element_index": None},
            ],
        },
        outcome="ok",
        error=None,
        total_latency_ms=3,
    )
    r = client.get(f"/runs/{run['id']}")
    assert "propre à" in r.text
    assert "{contact} #7" in r.text and "{other}" in r.text
