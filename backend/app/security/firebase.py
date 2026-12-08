"""Verify Firebase Authentication ID tokens on the server.

The browser signs the user in with the Firebase SDK and sends the ID token here once. The server checks
the RS256 signature against Google's published Firebase certificates, then checks issuer, audience,
expiry, subject, and email verification. Only a token that passes every check becomes an app session.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from cryptography import x509

from app.core.config import get_settings
from app.core.errors import BadGateway, Forbidden, PlatformNotAvailable, Unauthorized

CERTS_URL = "https://www.googleapis.com/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com"
_ALGORITHM = "RS256"
_CACHE_SECONDS = 3600
_MIN_REFETCH_SECONDS = 60

_lock = threading.Lock()
_cache: dict[str, Any] = {"certs": {}, "fetched_at": 0.0}


@dataclass(frozen=True)
class FirebaseIdentity:
    uid: str
    email: str
    name: str | None


def is_configured() -> bool:
    return bool(get_settings().firebase_project_id)


def _fetch_certificates() -> dict[str, str]:
    try:
        res = httpx.get(CERTS_URL, timeout=10.0)
        res.raise_for_status()
        data = res.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise BadGateway("Could not reach Firebase to verify sign-in.", code="FIREBASE_UNAVAILABLE") from exc
    if not isinstance(data, dict) or not data:
        raise BadGateway("Firebase returned no verification keys.", code="FIREBASE_UNAVAILABLE")
    return {str(kid): str(pem) for kid, pem in data.items()}


def _public_key_for(kid: str) -> Any:
    with _lock:
        now = time.monotonic()
        stale = now - float(_cache["fetched_at"]) > _CACHE_SECONDS
        # An unknown key id can mean Google rotated its keys. Refetch, but not on every bad token.
        unknown = kid not in _cache["certs"] and now - float(_cache["fetched_at"]) > _MIN_REFETCH_SECONDS
        if stale or unknown or not _cache["certs"]:
            _cache["certs"] = _fetch_certificates()
            _cache["fetched_at"] = now
        pem = _cache["certs"].get(kid)
    if pem is None:
        raise Unauthorized("Your sign-in could not be verified. Please try again.", code="FIREBASE_TOKEN_INVALID")
    certificate = x509.load_pem_x509_certificate(pem.encode("utf-8"))
    return certificate.public_key()


def verify_id_token(id_token: str) -> FirebaseIdentity:
    settings = get_settings()
    project_id = settings.firebase_project_id
    if not project_id:
        raise PlatformNotAvailable("Firebase sign-in is not set up on this server yet.", code="FIREBASE_NOT_CONFIGURED")

    def invalid() -> Unauthorized:
        return Unauthorized("Your sign-in could not be verified. Please try again.", code="FIREBASE_TOKEN_INVALID")

    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise invalid() from exc
    if header.get("alg") != _ALGORITHM or not isinstance(header.get("kid"), str):
        raise invalid()

    key = _public_key_for(header["kid"])
    try:
        claims = jwt.decode(
            id_token,
            key=key,
            algorithms=[_ALGORITHM],
            audience=project_id,
            issuer=f"https://securetoken.google.com/{project_id}",
            options={"require": ["exp", "iat", "auth_time", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise invalid() from exc

    uid = claims.get("sub")
    if not isinstance(uid, str) or not uid or len(uid) > 128:
        raise invalid()
    email = claims.get("email")
    if not isinstance(email, str) or not email:
        raise invalid()
    if claims.get("email_verified") is not True:
        # Email is the account key. An unverified address could be claimed by anyone, so it is never accepted.
        raise Forbidden("Verify your email address, then sign in again.", code="EMAIL_NOT_VERIFIED")
    name = claims.get("name")
    return FirebaseIdentity(uid=uid, email=email, name=name if isinstance(name, str) else None)
