"""Session tokens (HS256 JWT) issued after sign-in."""

from __future__ import annotations

from datetime import timedelta

import jwt

from app.core.config import get_settings
from app.core.errors import Unauthorized
from app.core.time import utcnow

_ALGORITHM = "HS256"
_ISSUER = "socialpilot-api"
_AUDIENCE = "socialpilot-web"


def create_access_token(user_id: str) -> str:
    settings = get_settings()
    now = utcnow()
    payload = {
        "sub": user_id,
        "iss": _ISSUER,
        "aud": _AUDIENCE,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expires_minutes),
        "typ": "access",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=_ALGORITHM)


def decode_access_token(token: str) -> str:
    settings = get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[_ALGORITHM],
            audience=_AUDIENCE,
            issuer=_ISSUER,
            options={"require": ["exp", "sub", "iat"]},
        )
    except jwt.PyJWTError as exc:
        raise Unauthorized(
            "Your session is invalid or has expired. Please sign in again.", code="TOKEN_INVALID"
        ) from exc
    if claims.get("typ") != "access":
        raise Unauthorized("Invalid session token.", code="TOKEN_INVALID")
    return str(claims["sub"])
