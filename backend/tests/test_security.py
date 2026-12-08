from __future__ import annotations

import base64
import hashlib

import pytest

from app.core.config import get_settings
from app.core.errors import Unauthorized
from app.security import pkce
from app.security.tokens import create_access_token, decode_access_token
from app.security.vault import TokenVault, VaultError


def _vault(active: str = "k1") -> TokenVault:
    return TokenVault(get_settings().encryption_key_map, active)


def test_vault_round_trip():
    vault = _vault()
    envelope = vault.encrypt("secret-token", context="oauth_token:row1:access")
    assert envelope.startswith("v1.k1.")
    assert "secret-token" not in envelope
    assert vault.decrypt(envelope, context="oauth_token:row1:access") == "secret-token"


def test_vault_nonce_is_random():
    vault = _vault()
    assert vault.encrypt("same", context="c") != vault.encrypt("same", context="c")


def test_vault_context_binding_prevents_row_swapping():
    vault = _vault()
    envelope = vault.encrypt("token-for-account-a", context="oauth_token:A:access")
    with pytest.raises(VaultError):
        vault.decrypt(envelope, context="oauth_token:B:access")
    with pytest.raises(VaultError):
        vault.decrypt(envelope, context="oauth_token:A:refresh")


def test_vault_detects_tampering():
    vault = _vault()
    envelope = vault.encrypt("token", context="c")
    parts = envelope.split(".")
    raw = bytearray(base64.urlsafe_b64decode(parts[3] + "=" * (-len(parts[3]) % 4)))
    raw[0] ^= 0x01
    parts[3] = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode()
    with pytest.raises(VaultError):
        vault.decrypt(".".join(parts), context="c")


def test_vault_reads_old_key_after_rotation():
    envelope = _vault("k1").encrypt("token", context="c")  # written with k1
    rotated = _vault("k0")
    assert rotated.decrypt(envelope, context="c") == "token"
    assert rotated.encrypt("new", context="c").startswith("v1.k0.")


def test_vault_error_never_contains_key_material():
    with pytest.raises(VaultError) as info:
        _vault().decrypt("v1.k1.AAAA.BBBB", context="c")
    assert "0101" not in str(info.value)


def test_pkce_matches_rfc7636_example():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert pkce.code_challenge_s256(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_state_is_hashed_for_storage():
    state = pkce.new_state()
    assert pkce.hash_state(state) != state
    assert pkce.hash_state(state) == hashlib.sha256(state.encode()).hexdigest()
    assert len(state) >= 32


def test_session_token_round_trip_and_rejection():
    token = create_access_token("user-1")
    assert decode_access_token(token) == "user-1"
    with pytest.raises(Unauthorized):
        decode_access_token(token + "tampered")
