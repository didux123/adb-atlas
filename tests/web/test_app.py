import asyncio

import pytest
from conftest import MESSAGING
from fastapi.testclient import TestClient

from adb_atlas.web.app import create_app
from adb_atlas.web.live import event_stream


@pytest.fixture
def client(seeded_store):
    return TestClient(create_app(seeded_store), base_url="http://127.0.0.1:8765")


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


# ---- §5.10: devices page ---------------------------------------------------------


def test_devices_pages_render_and_escape(client, seeded_store):
    from adb_atlas.contract import AppInfo, DeviceInfo

    seeded_store.upsert_device(
        "192.168.1.5:5555",
        DeviceInfo(
            model="<script>alert(1)</script>",
            android_version="10",
            apps=[AppInfo(package="com.a", version="1.2"), AppInfo(package="<b>x")],
        ),
    )
    r = client.get("/devices")
    assert r.status_code == 200
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text
    assert (
        "/devices/192.168.1.5%3A5555" in r.text or "/devices/192.168.1.5:5555" in r.text
    )
    d = client.get("/devices/192.168.1.5:5555")
    assert d.status_code == 200
    assert "com.a" in d.text and "1.2" in d.text
    assert "<b>x" not in d.text and "&lt;b&gt;x" in d.text
    assert "http://" not in d.text and "https://" not in d.text  # no external asset
    assert client.get("/devices/nope").status_code == 404


def test_nav_links_devices(client):
    assert 'href="/devices"' in client.get("/").text


def test_devices_page_empty(client):
    r = client.get("/devices")
    assert r.status_code == 200 and "Aucun appareil" in r.text


def test_screen_page_shows_instance_templates(client, seeded_store):
    from adb_atlas.recipe import RecipeStep

    sid = first_screen(seeded_store).id
    seeded_store.save_policy(
        goal="Ouvrir {contact}",
        screen_id=sid,
        recipe=[RecipeStep(type="back")],
        scope="goal",
        instance_templates=["{contact}"],
    )
    r = client.get(f"/screens/{sid}")
    assert "propre à" in r.text and "{contact}" in r.text


def test_home_screen_badge_on_tree_and_screen_page(client, seeded_store):
    sid = first_screen(seeded_store).id
    assert "🏠" not in client.get(f"/screens/{sid}").text
    seeded_store.set_screen_home(sid, True)
    page = client.get(f"/screens/{sid}").text
    assert "🏠" in page and "accueil de l'app" in page
    assert "🏠" in client.get(f"/apps/{MESSAGING}").text
