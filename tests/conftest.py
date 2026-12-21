import os
from pathlib import Path

import pytest

from adb_atlas.knowledge.store import AtlasStore, upgrade

FIXTURES = Path(__file__).parent / "fixtures" / "dumps"


@pytest.fixture
def store():
    s = AtlasStore("sqlite+pysqlite:///:memory:")
    s.create_all()
    yield s
    s.engine.dispose()


@pytest.fixture
def pg_store():
    url = os.environ.get("ATLAS_TEST_PG_URL")
    if not url:
        pytest.skip("ATLAS_TEST_PG_URL not set")
    from sqlalchemy import create_engine, text

    def wipe() -> None:
        eng = create_engine(url)
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
        eng.dispose()

    wipe()
    upgrade(url)
    s = AtlasStore(url)
    yield s
    s.engine.dispose()
    wipe()
