import asyncio

import pytest
from conftest import MESSAGING
from fastapi.testclient import TestClient

from adb_atlas.web.app import create_app
from adb_atlas.web.live import event_stream


@pytest.fixture
def client(seeded_store):
    return TestClient(create_app(seeded_store))


def first_screen(store):
    return store.app_graph(MESSAGING)[0][0]


def test_pages_render(client, seeded_store):
    assert client.get("/").status_code == 200
    assert MESSAGING in client.get("/").text
    r = client.get(f"/apps/{MESSAGING}")
    assert r.status_code == 200 and "Liste" in r.text and "Conversation" in r.text
    sid = first_screen(seeded_store).id
    r = client.get(f"/screens/{sid}")
    assert r.status_code == 200 and "Liste" in r.text
    t = client.get(f"/screens/{sid}/thumbnail.jpg")
    assert t.headers["content-type"] == "image/jpeg"
    assert client.get("/runs").status_code == 200


def test_run_page_shows_steps_and_masks(client, seeded_store):
    runs = seeded_store.recent_runs()
    assert len(runs) == 2
    text = "".join(client.get(f"/runs/{r['id']}").text for r in runs)
    assert "src-atlas" in text and "src-ai" in text
    r = client.get(f"/runs/{runs[0]['id']}")
    assert r.status_code == 200
    assert "***" in r.text and "top secret" not in r.text
    assert "top secret" not in client.get("/runs").text


def test_unknown_things_404(client):
    assert client.get("/screens/9999").status_code == 404
    assert client.get("/screens/9999/thumbnail.jpg").status_code == 404
    assert client.get("/runs/nope").status_code == 404
    assert client.get("/apps/unknown.pkg").status_code == 404


def test_no_external_assets(client):
    text = client.get("/").text
    assert "http://" not in text and "https://" not in text
    assert client.get("/static/app.css").status_code == 200


def test_event_stream_emits_after_write(seeded_store):
    async def go():
        gen = event_stream(seeded_store, poll_interval=0.05)
        task = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0.2)
        assert not task.done()  # nothing changed yet
        run = seeded_store.recent_runs()[0]
        seeded_store.add_run_step(run["id"], idx=99, source="atlas")
        ev = await asyncio.wait_for(task, 3)
        await gen.aclose()
        return ev

    assert asyncio.run(go()) == {"type": "change"}
