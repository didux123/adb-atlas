import pytest

from adb_atlas import Atlas, AtlasConfig


@pytest.fixture
def atlas_factory(store):
    """Build an Atlas on the in-memory SQLite `store` with the given navigator."""

    def make(nav, **config) -> Atlas:
        cfg = AtlasConfig(db_url=store.db_url, **config)
        return Atlas(cfg, navigator=nav, store=store)

    return make
