"""Play scripted runs (FakeNavigator, no AI, no phone) against an atlas database.

Usage:  uv run python scripts/demo_seed.py [DB_URL]     (default: $ATLAS_DB_URL)

Leave `uv run atlas web` open on the same database: the page updates live as
each step is written (one step every --delay seconds, default 1).
Needs tests/fixtures (run from the repository root).
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import time
from pathlib import Path

from PIL import Image

from adb_atlas import Atlas, AtlasConfig, Outcome, Secret
from adb_atlas.ai.schema import AiAction, NavigatorResponse
from adb_atlas.contract import Observation
from adb_atlas.knowledge.store import AtlasStore
from adb_atlas.screen.parse import iter_nodes, parse_dump
from adb_atlas.testing import FakeNavigator

DUMPS = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "dumps"
PACKAGE = "com.google.android.apps.messaging"
GOAL = "Envoyer {message} à {contact}"


def _xml(name: str) -> str:
    return (DUMPS / name).read_text(encoding="utf-8")


def _idx(name: str, rid: str) -> int:
    for n in iter_nodes(parse_dump(_xml(name))):
        if n.resource_id.endswith(rid):
            return n.index
    raise LookupError(rid)


def _shot(color: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1080, 2400), color).save(buf, format="PNG")
    return buf.getvalue()


def _resp(name: str, actions=(), goal_reached=False) -> NavigatorResponse:
    return NavigatorResponse(
        screen_name=name,
        screen_description=f"Écran « {name} » (démo)",
        is_obstacle=False,
        is_loading=False,
        actions=list(actions),
        goal_reached=goal_reached,
        impossible_reason=None,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("db_url", nargs="?", default=os.environ.get("ATLAS_DB_URL"))
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between steps")
    args = ap.parse_args()
    if not args.db_url:
        print("give a DB URL or set ATLAS_DB_URL", file=sys.stderr)
        return 1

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
    atlas = Atlas(
        AtlasConfig(db_url=args.db_url), navigator=nav, store=AtlasStore(args.db_url)
    )
    screens = [
        "messages_list_3.xml",
        "conversation_empty.xml",
        "conversation_filled.xml",
        "conversation_empty.xml",
    ]
    for device in ("demo-1", "demo-2"):  # the second run replays the first
        run = atlas.start_run(
            device, GOAL, {"contact": "Paul", "message": Secret("démo secret")}
        )
        for name in screens:
            time.sleep(args.delay)
            action = run.next_step(
                Observation(
                    ui_dump=_xml(name),
                    package=PACKAGE,
                    screen_size=(1080, 2400),
                    screenshot=_shot("navy"),
                )
            )
            print(device, action.type, action.source)
            if action.type in ("done", "failed"):
                break
            run.report(Outcome(ok=True))
        run.finish("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
