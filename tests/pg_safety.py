"""Guard of the PostgreSQL test fixtures: never run tests against the real atlas DB."""

from sqlalchemy.engine import make_url

PG_DEFAULT_PORT = 5432


def _where(url: str) -> tuple[str, int, str]:
    u = make_url(url)
    host = (u.host or "localhost").lower()
    return host, u.port or PG_DEFAULT_PORT, u.database or ""


def same_database(test_url: str, real_url: str | None) -> bool:
    """True when `test_url` names the database `real_url` (ATLAS_DB_URL) points to:
    same host, port and database name ("localhost" vs "127.0.0.1" not unified)."""
    if not real_url:
        return False
    return _where(test_url) == _where(real_url)
