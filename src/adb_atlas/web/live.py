"""Change notifications: LISTEN on PostgreSQL, polling on SQLite."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy.engine import make_url

from adb_atlas.knowledge.store import CHANNEL, AtlasStore

POLL_INTERVAL = 2.0


def conninfo(db_url: str) -> str:
    """SQLAlchemy URL → libpq URI (drops the '+psycopg' driver suffix)."""
    return (
        make_url(db_url)
        .set(drivername="postgresql")
        .render_as_string(hide_password=False)
    )


async def _listen(store: AtlasStore) -> AsyncIterator[dict[str, Any]]:
    import psycopg

    # needs a direct/session connection: LISTEN does not survive a transaction pooler
    conn = await psycopg.AsyncConnection.connect(
        conninfo(store.db_url), autocommit=True
    )
    try:
        await conn.execute(f"LISTEN {CHANNEL}")
        async for note in conn.notifies():
            try:
                payload = json.loads(note.payload)
            except ValueError:
                payload = {"type": "change"}
            yield payload
    finally:
        await conn.close()


async def _poll(store: AtlasStore, interval: float) -> AsyncIterator[dict[str, Any]]:
    marker = await asyncio.to_thread(store.last_change_marker)
    while True:
        await asyncio.sleep(interval)
        current = await asyncio.to_thread(store.last_change_marker)
        if current != marker:
            marker = current
            yield {"type": "change"}


async def event_stream(
    store: AtlasStore, poll_interval: float = POLL_INTERVAL
) -> AsyncIterator[dict[str, Any]]:
    source = _listen(store) if store.is_postgres else _poll(store, poll_interval)
    try:
        async for event in source:
            yield event
    finally:
        await source.aclose()  # closes the PG connection on disconnect
