"""Google sign-in (OpenID Connect, authorization code + PKCE), handled entirely by the FastAPI backend.

The browser never receives a Google token and never talks to Google's token endpoint. On success the
backend issues the same session token as password sign-in. FastAPI remains the only web session.

State: a short-lived HS256 JWT signed with JWT_SECRET. It carries the PKCE verifier, a nonce, and an
expiry. It is bound to this flow by its `typ` claim. Google's authorization codes are single use.

ID token: received directly from Google's token endpoint over TLS in the same request. OpenID Connect
allows skipping the signature check in that case, so the checks here are issuer, audience, expiry,
nonce, and a verified email. Signature checks are not used.
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.time import utcnow
from app.models import User
from app.models.base import new_id
from app.security.passwords import hash_password
from app.security.pkce import code_challenge_s256, new_code_verifier
from app.security.tokens import create_access_token
from app.services.audit import record
from app.services.auth import normalize_email
from app.services.workspaces import create_workspace

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
CODE_EXCHANGE_URL = "https://oauth2.googleapis.com/token"
ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
STATE_TYPE = "google_state"
STATE_TTL = timedelta(minutes=10)
_ALGORITHM = "HS256"


def is_configured() -> bool:
    s = get_settings()
    return bool(s.google_client_id and s.google_client_secret)


def redirect_uri() -> str:
    return f"{get_settings().public_api_url.rstrip('/')}/api/auth/google/callback"


def start_url(now=None) -> str:
    if not is_configured():
        raise AppError("Google sign-in is not configured.", code="GOOGLE_NOT_CONFIGURED")
    settings = get_settings()
    now = now or utcnow()
    verifier = new_code_verifier()
    nonce = secrets.token_urlsafe(16)
    state = jwt.encode(
        {"typ": STATE_TYPE, "v": verifier, "n": nonce, "iat": now, "exp": now + STATE_TTL},
        settings.jwt_secret,
        algorithm=_ALGORITHM,
    )
    query = urlencode(
        {
            "client_id": settings.google_client_id,
            "redirect_uri": redirect_uri(),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge_s256(verifier),
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
    )
    return f"{AUTH_ENDPOINT}?{query}"


def _decode_state(state: str) -> dict[str, Any]:
    try:
        claims = jwt.decode(state, get_settings().jwt_secret, algorithms=[_ALGORITHM], options={"require": ["exp"]})
    except jwt.PyJWTError as exc:
        raise _state_error() from exc
    if claims.get("typ") != STATE_TYPE or not claims.get("v") or not claims.get("n"):
        raise _state_error()
    return claims


def _state_error() -> AppError:
    return AppError("This sign-in attempt is invalid or expired. Please try again.", code="OAUTH_STATE_INVALID")


def finish_sign_in(
    db: Session, *, code: str, state: str, transport: httpx.BaseTransport | None = None
) -> tuple[User, str]:
    """Complete sign-in. Returns the user and a FastAPI session token."""
    if not is_configured():
        raise AppError("Google sign-in is not configured.", code="GOOGLE_NOT_CONFIGURED")
    settings = get_settings()
    claims = _decode_state(state)

    try:
        with httpx.Client(timeout=15.0, transport=transport, follow_redirects=False) as client:
            response = client.post(
                CODE_EXCHANGE_URL,
                data={
                    "code": code,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "redirect_uri": redirect_uri(),
                    "grant_type": "authorization_code",
                    "code_verifier": claims["v"],
                },
            )
    except httpx.HTTPError as exc:
        raise AppError("Could not reach Google. Please try again.", code="GOOGLE_UNAVAILABLE") from exc
    if response.status_code != 200:
        raise AppError("Google did not complete the sign-in. Please try again.", code="GOOGLE_EXCHANGE_FAILED")

    id_token = response.json().get("id_token")
    if not isinstance(id_token, str):
        raise AppError("Google did not return an identity.", code="GOOGLE_EXCHANGE_FAILED")
    identity = _verified_identity(id_token, nonce=claims["n"], client_id=settings.google_client_id)

    email = normalize_email(identity["email"])
    user = db.query(User).filter(User.email == email).one_or_none()
    if user is None:
        # Google-only account: an unguessable password hash means password sign-in cannot match it.
        user = User(
            id=new_id(),
            email=email,
            password_hash=hash_password(secrets.token_urlsafe(48)),
            name=(identity.get("name") or email.split("@", 1)[0])[:120],
        )
        db.add(user)
        db.flush()
        workspace = create_workspace(db, user_id=user.id, name=f"{user.name}'s workspace"[:120])
        record(
            db,
            workspace_id=workspace.id,
            actor_user_id=user.id,
            action="auth.google_signup",
            entity_type="user",
            entity_id=user.id,
        )
    else:
        record(
            db,
            workspace_id=None,
            actor_user_id=user.id,
            action="auth.google_signin",
            entity_type="user",
            entity_id=user.id,
        )
    db.commit()
    return user, create_access_token(user.id)


def _verified_identity(id_token: str, *, nonce: str, client_id: str) -> dict[str, Any]:
    # Signature checks are skipped by design (see module docstring). With signature verification
    # off, PyJWT also skips its audience and expiry checks, so every claim is enforced explicitly here.
    try:
        claims = jwt.decode(id_token, options={"verify_signature": False, "verify_aud": False, "verify_exp": False})
    except jwt.PyJWTError as exc:
        raise AppError("Google returned an invalid identity.", code="GOOGLE_EXCHANGE_FAILED") from exc
    if claims.get("iss") not in ISSUERS:
        raise AppError("Google returned an identity from an unexpected issuer.", code="GOOGLE_EXCHANGE_FAILED")
    audience = claims.get("aud")
    if audience != client_id and not (isinstance(audience, list) and client_id in audience and len(audience) == 1):
        raise AppError("Google returned an identity for another application.", code="GOOGLE_EXCHANGE_FAILED")
    exp = claims.get("exp")
    if not isinstance(exp, int | float) or exp <= utcnow().timestamp():
        raise AppError("Google returned an expired identity.", code="GOOGLE_EXCHANGE_FAILED")
    if claims.get("nonce") != nonce:
        raise _state_error()
    if claims.get("email_verified") is not True or not isinstance(claims.get("email"), str):
        raise AppError("Your Google account email is not verified.", code="GOOGLE_EMAIL_UNVERIFIED")
    return claims
