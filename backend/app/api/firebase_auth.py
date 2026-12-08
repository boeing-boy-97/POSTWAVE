"""Firebase sign-in route. Exchanges a verified Firebase ID token for the app's session token."""

from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy.orm import Session

from app.api.deps import AuthDbSession
from app.schemas import AuthOut, FirebaseSigninIn, UserOut, WorkspaceOut
from app.security import firebase as firebase_security
from app.security.tokens import create_access_token
from app.services import firebase_auth as firebase_svc

router = APIRouter(prefix="/api")


@router.post("/auth/firebase", response_model=AuthOut)
def firebase_sign_in(body: FirebaseSigninIn, db: Session = AuthDbSession) -> AuthOut:
    identity = firebase_security.verify_id_token(body.id_token)
    user, workspace = firebase_svc.sign_in(db, identity=identity)
    return AuthOut(
        token=create_access_token(user.id),
        user=UserOut.model_validate(user),
        workspace=WorkspaceOut(id=workspace.id, name=workspace.name, role="owner") if workspace else None,
    )
