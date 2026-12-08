"""Test fixtures. Requires a PostgreSQL database: set TEST_DATABASE_URL (default below).

Migrations are applied once per session with Alembic, so every test runs against the real schema.
Tables are truncated between tests.
"""

from __future__ import annotations

import os

_TEST_DB = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://postgres:@/socialpilot_test?host=/tmp/pgdata",
)
os.environ["DATABASE_URL"] = _TEST_DB
# Tests always use fixed values, never whatever happens to be exported in the shell.
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-0123456789"
os.environ["ENCRYPTION_KEYS"] = "k1:" + "01" * 32 + ",k0:" + "02" * 32
os.environ["ENCRYPTION_ACTIVE_KEY_ID"] = "k1"
os.environ["FRONTEND_URL"] = "http://localhost:5173"
os.environ["PUBLIC_API_URL"] = "http://localhost:8000"
os.environ["APP_ENV"] = "test"
# Rate limits would block the many sign-in calls in these tests. test_rate_limit.py enables them.
os.environ["RATE_LIMIT_ENABLED"] = "false"

from collections.abc import Iterator  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

import app.models  # noqa: E402,F401
from app.core.config import get_settings  # noqa: E402
from app.database.base import Base  # noqa: E402
from app.database.session import get_engine, session_factory, set_rls_system  # noqa: E402

get_settings.cache_clear()
BACKEND_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> Iterator[None]:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    command.upgrade(cfg, "head")
    yield


@pytest.fixture()
def db(migrated_database: None) -> Iterator[Session]:
    tables = ", ".join(f'"{t.name}"' for t in reversed(Base.metadata.sorted_tables))
    with get_engine().begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    session = session_factory()()
    # Service-level tests act as the trusted system. RLS-specific tests switch to a user context explicitly.
    set_rls_system(session)
    try:
        yield session
    finally:
        session.close()
