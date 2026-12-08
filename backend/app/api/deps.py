from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from app.core.errors import Unauthorized
from app.database.session import get_db, get_system_db, set_rls_user
from app.models import User
from app.security.tokens import decode_access_token


def get_session() -> Iterator[Session]:
    yield from get_db()


def get_auth_session() -> Iterator[Session]:
    """Sessions for sign-up and sign-in only. No user exists yet, so these run as the system."""
    yield from get_system_db()


DbSession = Depends(get_session)
AuthDbSession = Depends(get_auth_session)


def current_user(
    db: Session = DbSession,
    authorization: str | None = Header(default=None),
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise Unauthorized("Sign in to continue.", code="AUTH_REQUIRED")
    user_id = decode_access_token(authorization[7:].strip())
    # From here on every query in this request is scoped to this user by row-level security.
    set_rls_user(db, user_id)
    user = db.get(User, user_id)
    if user is None:
        raise Unauthorized("Your session is invalid. Please sign in again.", code="TOKEN_INVALID")
    return user


CurrentUser = Depends(current_user)
