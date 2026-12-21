import io
from pathlib import Path

import pytest
from PIL import Image

from adb_atlas import Atlas, AtlasConfig, Outcome, Secret
from adb_atlas.ai.schema import AiAction, NavigatorResponse
from adb_atlas.contract import Observation
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.testing import FakeNavigator

DUMPS = Path(__file__).parent.parent / "fixtures" / "dumps"
MESSAGING = "com.google.android.apps.messaging"


def _obs(name: str, shot: bytes) -> Observation:
    xml = (DUMPS / name).read_text(encoding="utf-8")
    return Observation(
        ui_dump=xml, package=MESSAGING, screen_size=(1080, 2400), screenshot=shot
    )


def _idx(name: str, rid: str) -> int:
    root = parse_dump((DUMPS / name).read_text(encoding="utf-8"))
    for n in iter_nodes(root):
        if n.resource_id.endswith(rid):
            return n.index
    raise LookupError(rid)


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1080, 2400), "navy").save(buf, format="PNG")
    return buf.getvalue()


def _resp(name, actions=(), goal_reached=False):
    return NavigatorResponse(
        screen_name=name,
        screen_description="desc",
        is_obstacle=False,
        is_loading=False,
        actions=list(actions),
        goal_reached=goal_reached,
        impossible_reason=None,
    )


@pytest.fixture
def seeded_store(store):
    """A store filled by a real scripted run (Liste → Conversation → done)."""
    fab = _idx("messages_list_3.xml", "start_chat_fab")
    edit = _idx("conversation_empty.xml", "compose_message_text")
    send = _idx("conversation_empty.xml", "send_message_button_icon")
    nav = FakeNavigator(
        [
            _resp("Liste", [AiAction(type="tap", element_index=fab)]),
            _resp(
                "Conversation",
                [
                    AiAction(
                        type="type_text",
                        element_index=edit,
                        text_template="{message}",
                        field_role="corps",
                    ),
                    AiAction(type="tap", element_index=send),
                ],
            ),
            _resp("Conversation", goal_reached=True),
            _resp("Conversation", goal_reached=True),
        ]
    )
    atlas = Atlas(AtlasConfig(db_url=store.db_url), navigator=nav, store=store)
    shot = _png()
    steps = [
        "messages_list_3.xml",
        "conversation_empty.xml",
        "conversation_filled.xml",
        "conversation_empty.xml",
    ]
    for device in ("d1", "d2"):  # second run replays what the first learned
        run = atlas.start_run(
            device,
            "Envoyer {message} à {contact}",
            {"contact": "Paul", "message": Secret("top secret")},
        )
        for name in steps:
            a = run.next_step(_obs(name, shot))
            if a.type in ("done", "failed"):
                break
            run.report(Outcome(ok=True))
        run.finish("done")
    return store
