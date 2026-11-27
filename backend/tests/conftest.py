"""Shared test harness.

Every later test gets, without extra setup:

- ``db``: a real PostgreSQL database, migrated to head, emptied after each test.
- ``seeded_db``: the same database with the demo clinic loaded.
- ``redis_client``: a real Redis database, flushed before and after each test.
- ``clock``: a controllable clock (``clock.advance(minutes=5)``). Tests never wait in real time.
- ``sms``: the fake SMS provider that captures every message.
- ``client``: a FastAPI test client wired with all of the above.

Point the suite at other servers with TEST_DATABASE_URL and TEST_REDIS_URL.
"""

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import text

from app.clock import FakeClock
from app.config import Settings
from app.db import make_engine
from app.defaults import install_defaults
from app.main import create_app
from app.notifications.sms import FakeSmsProvider
from seed.load import load_seed

BACKEND_DIR = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://clinic:clinic@localhost:5432/clinic_test"
)
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")

# 2026-03-02 09:00 in IST (the branch timezone), a Monday.
START_OF_TEST_TIME = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(environment="test", database_url=TEST_DATABASE_URL, redis_url=TEST_REDIS_URL)


@pytest.fixture(scope="session")
def engine(settings):
    engine = make_engine(settings)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
    command.upgrade(cfg, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine):
    """A real, freshly migrated database (default policies and retention rows only).

    Every table is reset after the test.
    """
    yield engine
    with engine.begin() as conn:
        tables = conn.execute(
            text(
                "SELECT string_agg(quote_ident(tablename), ', ') FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
            )
        ).scalar_one()
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        install_defaults(conn)  # the state a freshly migrated database starts in


@pytest.fixture
def seeded_db(db):
    with db.begin() as conn:
        load_seed(conn)
    return db


@pytest.fixture
def redis_client(settings):
    client = Redis.from_url(settings.redis_url, decode_responses=True)
    client.flushdb()
    yield client
    client.flushdb()
    client.close()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(START_OF_TEST_TIME)


@pytest.fixture
def sms() -> FakeSmsProvider:
    return FakeSmsProvider()


@pytest.fixture
def client(settings, db, redis_client, clock, sms):
    app = create_app(settings=settings, clock=clock, sms=sms)
    with TestClient(app) as test_client:
        yield test_client
