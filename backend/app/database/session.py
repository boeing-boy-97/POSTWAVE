"""Database sessions with row-level security.

Every transaction runs as the restricted `postwave_app` role (NOBYPASSRLS) and carries the caller's
identity in transaction-local settings. Policies in migration c1a2b3d4e5f6 read those settings.

- No context set: the session sees and writes nothing (fail closed).
- `set_rls_user`: a verified end user (the bearer token has been checked).
- `set_rls_system`: trusted server paths only (sign-up/sign-in, OAuth callback, publishing worker).

Settings are re-applied at the start of every transaction, so commits inside a request do not drop them.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.session import SessionTransaction

from app.core.config import get_settings

RLS_ROLE = "postwave_app"


@lru_cache
def get_engine(url: str | None = None) -> Engine:
    return create_engine(url or get_settings().database_url, pool_pre_ping=True, future=True)


@lru_cache
def _session_factory(url: str | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(url), expire_on_commit=False, autoflush=False)


def session_factory(url: str | None = None) -> sessionmaker[Session]:
    return _session_factory(url)


def _apply_context(connection: Connection, user_id: str, system: bool) -> None:
    connection.exec_driver_sql(f"SET LOCAL ROLE {RLS_ROLE}")
    connection.execute(
        text("SELECT set_config('app.user_id', :uid, true), set_config('app.system', :sys, true)"),
        {"uid": user_id, "sys": "on" if system else "off"},
    )


@event.listens_for(Session, "after_begin")
def _on_begin(session: Session, _transaction: SessionTransaction, connection: Connection) -> None:
    _apply_context(
        connection,
        user_id=session.info.get("rls_user_id") or "",
        system=bool(session.info.get("rls_system")),
    )


def set_rls_user(session: Session, user_id: str) -> None:
    """Scope this session to one authenticated user. Call only after the token has been verified."""
    session.info["rls_user_id"] = user_id
    session.info["rls_system"] = False
    if session.in_transaction():
        _apply_context(session.connection(), user_id=user_id, system=False)


def set_rls_system(session: Session) -> None:
    """Trusted server path. Never call this with data from a request body or query string."""
    session.info["rls_system"] = True
    if session.in_transaction():
        _apply_context(session.connection(), user_id="", system=True)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, closed afterwards. No context until auth sets one."""
    session = _session_factory()()
    try:
        yield session
    finally:
        session.close()


def get_system_db() -> Iterator[Session]:
    """FastAPI dependency for the few pre-auth routes that must act before a user is known."""
    session = _session_factory()()
    set_rls_system(session)
    try:
        yield session
    finally:
        session.close()


def reset_engine_cache() -> None:
    _session_factory.cache_clear()
    get_engine.cache_clear()
