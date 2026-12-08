"""Authenticated encryption for provider tokens and PKCE verifiers (AES-256-GCM).

Envelope format:  v1.<key_id>.<base64url nonce (12 bytes)>.<base64url ciphertext+tag>

- A fresh random 96-bit nonce is generated for every encryption.
- `context` is bound as associated data. Ciphertext moved to a different row or purpose fails to
  decrypt, which prevents token swapping between accounts.
- The key id is in the envelope, so keys can be rotated: new writes use the active key, and old
  envelopes keep decrypting while their key is still configured.
"""

from __future__ import annotations

import base64
import os
from functools import lru_cache

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import get_settings

_VERSION = "v1"
_NONCE_BYTES = 12


class VaultError(Exception):
    """Raised when ciphertext cannot be authenticated or decrypted. Never includes key material."""


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


class TokenVault:
    def __init__(self, keys: dict[str, bytes], active_key_id: str) -> None:
        if active_key_id not in keys:
            raise VaultError("Active encryption key id is not configured.")
        self._keys = dict(keys)
        self._active = active_key_id

    @property
    def active_key_id(self) -> str:
        return self._active

    def encrypt(self, plaintext: str, *, context: str) -> str:
        if not context:
            raise VaultError("An encryption context is required.")
        nonce = os.urandom(_NONCE_BYTES)
        sealed = AESGCM(self._keys[self._active]).encrypt(nonce, plaintext.encode("utf-8"), context.encode("utf-8"))
        return f"{_VERSION}.{self._active}.{_b64e(nonce)}.{_b64e(sealed)}"

    def decrypt(self, envelope: str, *, context: str) -> str:
        try:
            version, key_id, nonce_text, body_text = envelope.split(".")
        except ValueError as exc:
            raise VaultError("Malformed ciphertext.") from exc
        if version != _VERSION:
            raise VaultError("Unsupported ciphertext version.")
        key = self._keys.get(key_id)
        if key is None:
            raise VaultError("Ciphertext was encrypted with a key that is no longer configured.")
        try:
            plaintext = AESGCM(key).decrypt(_b64d(nonce_text), _b64d(body_text), context.encode("utf-8"))
        except (InvalidTag, ValueError) as exc:
            raise VaultError("Ciphertext failed authentication.") from exc
        return plaintext.decode("utf-8")


@lru_cache
def get_vault() -> TokenVault:
    settings = get_settings()
    return TokenVault(settings.encryption_key_map, settings.encryption_active_key_id)


def reset_vault_cache() -> None:
    get_vault.cache_clear()
