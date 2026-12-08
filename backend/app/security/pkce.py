"""PKCE (RFC 7636) and OAuth state helpers."""

from __future__ import annotations

import base64
import hashlib
import secrets


def new_code_verifier() -> str:
    # 96 random bytes -> 128 url-safe characters (RFC 7636 allows 43 to 128).
    return base64.urlsafe_b64encode(secrets.token_bytes(96)).rstrip(b"=").decode("ascii")


def code_challenge_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def new_state() -> str:
    return secrets.token_urlsafe(32)


def hash_state(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()
