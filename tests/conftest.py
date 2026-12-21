import os
import uuid
from pathlib import Path

import pytest
from pg_safety import same_database
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from adb_atlas.knowledge.models import Base
from adb_atlas.knowledge.store import AtlasStore, upgrade

FIXTURES = Path(__file__).parent / "fixtures" / "dumps"


@pytest.fixture
def store():
    s = AtlasStore("sqlite+pysqlite:///:memory:")
    s.create_all()
    yield s
    s.engine.dispose()


@pytest.fixture(scope="session")
def pg_test_url():
    """Throwaway database on the server ATLAS_TEST_PG_URL points to (never that database)."""
    raw = os.environ.get("ATLAS_TEST_PG_URL")
    if not raw:
        pytest.skip("ATLAS_TEST_PG_URL not set")
    server = make_url(raw)
    if not server.host:
        pytest.fail("ATLAS_TEST_PG_URL must have an explicit host")
    real = os.environ.get("ATLAS_DB_URL")
    if same_database(raw, real):  # never connect to the real atlas database
        pytest.fail("ATLAS_TEST_PG_URL points at ATLAS_DB_URL's database: refused")
    name = f"atlas_test_{uuid.uuid4().hex[:8]}"
    if same_database(server.set(database=name).render_as_string(), real):
        pytest.fail("refusing to use the real atlas database for tests")
    admin = create_engine(server.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = server.set(database=name).render_as_string(hide_password=False)
    try:
        upgrade(url)
        yield url
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def pg_store(pg_test_url):
    s = AtlasStore(pg_test_url)
    yield s
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with s.engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    s.engine.dispose()
