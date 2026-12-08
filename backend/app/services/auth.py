from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, Unauthorized
from app.models import User, Workspace
from app.models.base import new_id
from app.security.passwords import burn_password_time, hash_password, verify_password
from app.services.audit import record
from app.services.workspaces import create_workspace


def normalize_email(email: str) -> str:
    return email.strip().lower()


def signup(db: Session, *, email: str, password: str, name: str, workspace_name: str) -> tuple[User, Workspace]:
    normalized = normalize_email(email)
    exists = db.scalar(select(User.id).where(User.email == normalized))
    if exists is not None:
        raise Conflict("An account with this email already exists. Please sign in instead.", code="ACCOUNT_EXISTS")
    user = User(id=new_id(), email=normalized, password_hash=hash_password(password), name=name.strip())
    db.add(user)
    db.flush()
    workspace = create_workspace(db, user_id=user.id, name=workspace_name.strip())
    record(
        db,
        workspace_id=workspace.id,
        actor_user_id=user.id,
        action="auth.signup",
        entity_type="user",
        entity_id=user.id,
    )
    db.commit()
    return user, workspace


def authenticate(db: Session, *, email: str, password: str) -> User:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None:
        burn_password_time(password)
        raise Unauthorized("Incorrect email or password.", code="INVALID_CREDENTIALS")
    if not verify_password(password, user.password_hash):
        raise Unauthorized("Incorrect email or password.", code="INVALID_CREDENTIALS")
    return user
