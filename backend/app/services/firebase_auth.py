"""Create or find the app user for a verified Firebase identity."""

from __future__ import annotations

import secrets

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import User, Workspace
from app.models.base import new_id
from app.security.firebase import FirebaseIdentity
from app.security.passwords import hash_password
from app.services.audit import record
from app.services.auth import normalize_email
from app.services.workspaces import create_workspace


def sign_in(db: Session, *, identity: FirebaseIdentity) -> tuple[User, Workspace | None]:
    email = normalize_email(identity.email)
    user = db.scalar(select(User).where(User.email == email))
    if user is not None:
        return user, None

    name = ((identity.name or "").strip() or email.split("@", 1)[0])[:120]
    # Firebase owns the credential, so the local password is an unguessable random value. Nobody can
    # sign in with it, and the password-based route still refuses it.
    user = User(id=new_id(), email=email, password_hash=hash_password(secrets.token_urlsafe(48)), name=name)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        # A concurrent first sign-in created the same account. Use that account.
        db.rollback()
        existing = db.scalar(select(User).where(User.email == email))
        if existing is None:
            raise
        return existing, None

    workspace = create_workspace(db, user_id=user.id, name=f"{name}'s workspace")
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
