"""OAuth state and PKCE: single use, expiry, hashed storage, verifier never leaves the server."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.core.time import utcnow
from app.domain.enums import AccountStatus, Role
from app.integrations.registry import override_connectors
from app.models import OAuthState, OAuthToken, SocialAccount, WorkspaceMember
from app.security.pkce import hash_state
from app.services import accounts
from app.services.auth import signup
from tests.fakes import FakeConnector


@pytest.fixture()
def owner(db):
    user, ws = signup(db, email="owner@example.com", password="correct-horse", name="Owner", workspace_name="Brand")
    db.commit()
    return user, ws


def _state_from(url: str) -> str:
    return parse_qs(urlparse(url).query)["state"][0]


def test_start_stores_only_hashed_state_and_encrypted_verifier(db, owner):
    user, ws = owner
    fake = FakeConnector()
    with override_connectors(fake):
        url = accounts.start_connection(db, user_id=user.id, workspace_id=ws.id, platform="BLUESKY")
    state = _state_from(url)
    row = db.scalar(select(OAuthState))
    assert row.state_hash == hash_state(state)
    assert state not in row.state_hash
    assert row.code_verifier_ct.startswith("v1.k1.")
    challenge = parse_qs(urlparse(url).query)["code_challenge"][0]
    assert challenge and "verifier" not in url


def test_full_callback_stores_encrypted_tokens_and_uses_matching_verifier(db, owner):
    user, ws = owner
    fake = FakeConnector()
    with override_connectors(fake):
        state = _state_from(accounts.start_connection(db, user_id=user.id, workspace_id=ws.id, platform="BLUESKY"))
        account = accounts.complete_connection(db, platform="BLUESKY", state=state, code="abc")
    assert account.status == AccountStatus.CONNECTED
    assert account.provider_account_id == "acct-1"
    token = db.scalar(select(OAuthToken).where(OAuthToken.social_account_id == account.id))
    assert token.access_token_ct.startswith("v1.")
    assert "access-abc" not in token.access_token_ct
    assert len(fake.exchanged_verifiers) == 1


def test_state_is_single_use(db, owner):
    user, ws = owner
    fake = FakeConnector()
    with override_connectors(fake):
        state = _state_from(accounts.start_connection(db, user_id=user.id, workspace_id=ws.id, platform="BLUESKY"))
        accounts.complete_connection(db, platform="BLUESKY", state=state, code="one")
        with pytest.raises(AppError) as replay:
            accounts.complete_connection(db, platform="BLUESKY", state=state, code="two")
    assert replay.value.code == "OAUTH_STATE_INVALID"
    assert len(fake.exchanged_verifiers) == 1


def test_unknown_state_is_rejected_before_any_provider_call(db, owner):
    fake = FakeConnector()
    with override_connectors(fake), pytest.raises(AppError) as info:
        accounts.complete_connection(db, platform="BLUESKY", state="made-up-state", code="x")
    assert info.value.code == "OAUTH_STATE_INVALID"
    assert fake.exchanged_verifiers == []


def test_expired_state_is_rejected(db, owner):
    user, ws = owner
    fake = FakeConnector()
    past = utcnow()
    with override_connectors(fake):
        state = _state_from(
            accounts.start_connection(db, user_id=user.id, workspace_id=ws.id, platform="BLUESKY", now=past)
        )
        later = past + timedelta(hours=1)
        with pytest.raises(AppError) as info:
            accounts.complete_connection(db, platform="BLUESKY", state=state, code="x", now=later)
    assert info.value.code == "OAUTH_STATE_INVALID"
    assert fake.exchanged_verifiers == []


def test_state_bound_to_platform(db, owner):
    user, ws = owner
    fake = FakeConnector()
    with override_connectors(fake):
        state = _state_from(accounts.start_connection(db, user_id=user.id, workspace_id=ws.id, platform="BLUESKY"))
        with pytest.raises(AppError):
            accounts.complete_connection(db, platform="MASTODON", state=state, code="x")


def test_failed_exchange_consumes_state_and_stores_nothing(db, owner):
    from app.integrations.base import ProviderRejected

    user, ws = owner
    fake = FakeConnector(exchange_error=ProviderRejected("denied by provider"))
    with override_connectors(fake):
        state = _state_from(accounts.start_connection(db, user_id=user.id, workspace_id=ws.id, platform="BLUESKY"))
        with pytest.raises(AppError) as info:
            accounts.complete_connection(db, platform="BLUESKY", state=state, code="x")
        assert info.value.code == "PROVIDER_EXCHANGE_FAILED"
        with pytest.raises(AppError):
            accounts.complete_connection(db, platform="BLUESKY", state=state, code="x")
    assert db.scalar(select(SocialAccount)) is None


def test_connect_without_registered_connector_is_explicit(db, owner):
    user, ws = owner
    with override_connectors(), pytest.raises(AppError) as info:
        accounts.start_connection(db, user_id=user.id, workspace_id=ws.id, platform="BLUESKY")
    assert info.value.code == "PLATFORM_NOT_AVAILABLE"
    assert db.scalar(select(OAuthState)) is None


def test_viewer_cannot_start_connection(db, owner):
    from app.core.errors import Forbidden
    from app.models import User
    from app.models.base import new_id
    from app.security.passwords import hash_password

    _, ws = owner
    viewer = User(id=new_id(), email="viewer@example.com", password_hash=hash_password("viewer-pass-1"), name="V")
    db.add(viewer)
    db.flush()
    db.add(WorkspaceMember(id=new_id(), workspace_id=ws.id, user_id=viewer.id, role=Role.VIEWER))
    db.commit()
    with override_connectors(FakeConnector()), pytest.raises(Forbidden):
        accounts.start_connection(db, user_id=viewer.id, workspace_id=ws.id, platform="BLUESKY")
