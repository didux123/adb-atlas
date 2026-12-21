"""The PG test guard refuses a test server URL that points at the real database."""

from pg_safety import same_database

REAL = "postgresql+psycopg://atlas:atlas@localhost:54329/atlas"


def test_same_database_when_host_port_and_name_match():
    assert same_database("postgresql+psycopg://other:pw@localhost:54329/atlas", REAL)
    assert same_database(
        "postgresql://u@db/atlas", "postgresql+psycopg://v@db:5432/atlas"
    )


def test_other_database_host_or_port_is_not_the_same():
    assert not same_database(
        "postgresql+psycopg://atlas:atlas@localhost:54329/postgres", REAL
    )
    assert not same_database("postgresql+psycopg://a@otherhost:54329/atlas", REAL)
    assert not same_database("postgresql+psycopg://a@localhost:5432/atlas", REAL)


def test_missing_real_url_is_never_the_same():
    assert not same_database("postgresql://u@db/atlas", None)
    assert not same_database("postgresql://u@db/atlas", "")
