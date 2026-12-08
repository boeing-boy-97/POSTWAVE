"""Two independent PostWave customers connect their own accounts. Nothing crosses between them.

Each customer signs up through the real API and gets their own workspace. Connections go through the
real OAuth start and callback endpoints. The fake connector only replaces the external platform.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.time import utcnow
from app.domain.enums import AccountStatus, JobStatus, PostStatus
from app.integrations.base import ProviderAccount, ProviderAuthError, TokenSet
from app.integrations.registry import override_connectors
from app.main import create_app
from app.models import ContentPost, OAuthToken, PublishingJob, SocialAccount
from app.publishing import worker
from app.services import scheduling
from tests.fakes import FakeConnector

PLATFORM = "BLUESKY"


class IdentityConnector(FakeConnector):
    """Each authorization code produces a different platform account, like real OAuth."""

    def get_account(self, access_token: str) -> ProviderAccount:
        code = access_token.removeprefix("access-")
        return ProviderAccount(provider_account_id=f"acct-{code}", display_name=f"Brand {code}", handle=f"@{code}")


@pytest.fixture()
def client(db):
    return TestClient(create_app())


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _customer(client: TestClient, email: str) -> dict:
    res = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "long-enough-pw", "name": email, "workspace_name": f"{email} ws"},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    ws = client.get("/api/workspaces", headers=_auth(body["token"])).json()[0]
    return {"token": body["token"], "user_id": body["user"]["id"], "ws": ws["id"], "email": email}


def _connect(client: TestClient, customer: dict, code: str) -> str:
    """Runs the real OAuth start and callback for one customer. Returns the connected account id."""
    started = client.post(
        f"/api/workspaces/{customer['ws']}/accounts/{PLATFORM}/connect", headers=_auth(customer["token"])
    )
    assert started.status_code == 200, started.text
    state = parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]
    callback = client.get(f"/api/oauth/bluesky/callback?code={code}&state={state}", follow_redirects=False)
    assert parse_qs(urlparse(callback.headers["location"]).query)["status"] == ["connected"]
    accounts = _list(client, customer)
    return next(a["id"] for a in accounts if a["provider_account_id"] == f"acct-{code}")


def _list(client: TestClient, customer: dict) -> list[dict]:
    res = client.get(f"/api/workspaces/{customer['ws']}/accounts", headers=_auth(customer["token"]))
    assert res.status_code == 200
    return res.json()


def _tokens_for(db, account_id: str) -> list[OAuthToken]:
    db.expire_all()
    return list(db.scalars(select(OAuthToken).where(OAuthToken.social_account_id == account_id)))


def _active_tokens(db, account_id: str) -> list[OAuthToken]:
    return [t for t in _tokens_for(db, account_id) if t.revoked_at is None]


# --- each customer sees only their own connections ----------------------------------------------
def test_each_customer_sees_only_their_own_connected_accounts(client, db):
    alice = _customer(client, "alice@example.com")
    bob = _customer(client, "bob@example.com")
    with override_connectors(IdentityConnector()):
        alice_account = _connect(client, alice, "alice")
        bob_account = _connect(client, bob, "bob")

    alice_ids = {a["id"] for a in _list(client, alice)}
    bob_ids = {a["id"] for a in _list(client, bob)}
    assert alice_ids == {alice_account}
    assert bob_ids == {bob_account}
    assert alice_account != bob_account


def test_customer_cannot_list_another_customers_workspace(client, db):
    alice = _customer(client, "alice2@example.com")
    bob = _customer(client, "bob2@example.com")
    with override_connectors(IdentityConnector()):
        _connect(client, alice, "alice")
    res = client.get(f"/api/workspaces/{alice['ws']}/accounts", headers=_auth(bob["token"]))
    assert res.status_code in (403, 404)
    assert "acct-alice" not in res.text


# --- a customer cannot publish through another customer's account ---------------------------------
def test_customer_cannot_publish_through_another_customers_account(client, db):
    alice = _customer(client, "alice3@example.com")
    bob = _customer(client, "bob3@example.com")
    with override_connectors(IdentityConnector()):
        alice_account = _connect(client, alice, "alice")
        _connect(client, bob, "bob")

    res = client.post(
        f"/api/workspaces/{bob['ws']}/posts",
        headers=_auth(bob["token"]),
        json={"body": "Hijack attempt", "account_ids": [alice_account], "timezone": "UTC"},
    )
    assert res.status_code == 422
    assert res.json()["code"] == "ACCOUNT_NOT_FOUND"
    # The error must not reveal whether the account exists in another workspace.
    assert "alice" not in res.text.lower()
    assert db.scalars(select(ContentPost).where(ContentPost.workspace_id == bob["ws"])).all() == []


def test_customer_cannot_schedule_a_post_targeting_another_customers_account(client, db):
    alice = _customer(client, "alice4@example.com")
    bob = _customer(client, "bob4@example.com")
    with override_connectors(IdentityConnector()):
        alice_account = _connect(client, alice, "alice")
        own_account = _connect(client, bob, "bob")

    created = client.post(
        f"/api/workspaces/{bob['ws']}/posts",
        headers=_auth(bob["token"]),
        json={"body": "Mine", "account_ids": [own_account], "timezone": "UTC"},
    )
    assert created.status_code == 201
    post_id = created.json()["id"]
    edit = client.put(
        f"/api/workspaces/{bob['ws']}/posts/{post_id}",
        headers=_auth(bob["token"]),
        json={"body": "Mine, retargeted", "account_ids": [alice_account], "timezone": "UTC"},
    )
    assert edit.status_code == 422
    assert edit.json()["code"] == "ACCOUNT_NOT_FOUND"


# --- a customer cannot disconnect another customer's account -----------------------------------------
def test_customer_cannot_disconnect_another_customers_account(client, db):
    alice = _customer(client, "alice5@example.com")
    bob = _customer(client, "bob5@example.com")
    fake = IdentityConnector()
    with override_connectors(fake):
        alice_account = _connect(client, alice, "alice")
        _connect(client, bob, "bob")

        res = client.post(
            f"/api/workspaces/{bob['ws']}/accounts/{alice_account}/disconnect", headers=_auth(bob["token"])
        )
        assert res.status_code in (403, 404)
        # Bob's attempt must not revoke Alice's credentials at the platform.
        assert fake.revoked == []

    db.expire_all()
    account = db.get(SocialAccount, alice_account)
    assert account.status == AccountStatus.CONNECTED
    assert len(_active_tokens(db, alice_account)) == 1


# --- tokens are never exposed through the API -------------------------------------------------------
def test_tokens_never_appear_in_any_customer_facing_response(client, db):
    alice = _customer(client, "alice6@example.com")
    with override_connectors(IdentityConnector()):
        started = client.post(
            f"/api/workspaces/{alice['ws']}/accounts/{PLATFORM}/connect", headers=_auth(alice["token"])
        )
        state = parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]
        callback = client.get(f"/api/oauth/bluesky/callback?code=alice&state={state}", follow_redirects=False)
        account_id = next(a["id"] for a in _list(client, alice))

    responses = [
        started.text,
        callback.headers.get("location", ""),
        client.get(f"/api/workspaces/{alice['ws']}/accounts", headers=_auth(alice["token"])).text,
        client.get(f"/api/workspaces/{alice['ws']}/posts", headers=_auth(alice["token"])).text,
        client.get(f"/api/workspaces/{alice['ws']}/audit", headers=_auth(alice["token"])).text,
    ]
    secrets = ["access-alice", "refresh-alice", "code_verifier", "code_verifier_ct", "access_token_ct"]
    for text in responses:
        for secret in secrets:
            assert secret not in text, f"{secret} leaked in a response"
    assert account_id not in ("", None)


# --- reconnect and disconnect -----------------------------------------------------------------------
def test_reconnect_keeps_the_same_account_and_replaces_the_token(client, db):
    alice = _customer(client, "alice7@example.com")
    with override_connectors(IdentityConnector()):
        first = _connect(client, alice, "alice")
        old_token_id = _active_tokens(db, first)[0].id
        second = _connect(client, alice, "alice")

    assert first == second
    db.expire_all()
    active = _active_tokens(db, first)
    assert len(active) == 1
    assert active[0].id != old_token_id
    assert db.get(SocialAccount, first).status == AccountStatus.CONNECTED


def test_disconnect_revokes_credentials_at_the_platform_and_locally(client, db):
    alice = _customer(client, "alice8@example.com")
    fake = IdentityConnector()
    with override_connectors(fake):
        account_id = _connect(client, alice, "alice")
        res = client.post(
            f"/api/workspaces/{alice['ws']}/accounts/{account_id}/disconnect", headers=_auth(alice["token"])
        )
        assert res.status_code == 200
        assert fake.revoked == ["access-alice"]

    db.expire_all()
    assert db.get(SocialAccount, account_id).status == AccountStatus.DISCONNECTED
    assert _active_tokens(db, account_id) == []


def test_disconnected_account_cannot_be_disconnected_twice(client, db):
    alice = _customer(client, "alice9@example.com")
    with override_connectors(IdentityConnector()):
        account_id = _connect(client, alice, "alice")
        client.post(f"/api/workspaces/{alice['ws']}/accounts/{account_id}/disconnect", headers=_auth(alice["token"]))
        again = client.post(
            f"/api/workspaces/{alice['ws']}/accounts/{account_id}/disconnect", headers=_auth(alice["token"])
        )
    assert again.status_code == 409
    assert again.json()["code"] == "ALREADY_DISCONNECTED"


# --- expired tokens -----------------------------------------------------------------------------------
def test_expired_token_that_cannot_refresh_blocks_publishing_and_asks_for_reconnect(client, db):
    alice = _customer(client, "alice10@example.com")
    now = utcnow()
    fake = IdentityConnector()
    with override_connectors(fake):
        account_id = _connect(client, alice, "alice")
        # Force the stored token to be expired and the refresh to fail with a provider auth error.
        for row in _active_tokens(db, account_id):
            row.access_expires_at = now - timedelta(minutes=5)
            row.refresh_token_ct = None
        db.commit()
        fake.refresh_error = ProviderAuthError("token revoked")

        from app.services import approvals, content

        post = content.create_post(
            db,
            user_id=alice["user_id"],
            workspace_id=alice["ws"],
            body="Expired",
            account_ids=[account_id],
            timezone="UTC",
        )
        approvals.submit(db, user_id=alice["user_id"], workspace_id=alice["ws"], post_id=post.id)
        approvals.approve(
            db, user_id=alice["user_id"], workspace_id=alice["ws"], post_id=post.id, version_number=1, comment=None
        )
        when = now + timedelta(hours=1)
        scheduling.schedule(
            db, user_id=alice["user_id"], workspace_id=alice["ws"], post_id=post.id, scheduled_at=when, now=now
        )
        worker.run_once(db, now=when + timedelta(seconds=5), worker_id="test", max_jobs=50)

    assert fake.publish_calls == []  # nothing was sent with the expired credential
    db.expire_all()
    account = db.get(SocialAccount, account_id)
    assert account.status == AccountStatus.ACTION_REQUIRED
    assert account.last_error_code == "TOKEN_EXPIRED"
    job = db.scalars(select(PublishingJob).where(PublishingJob.post_id == post.id)).one()
    assert job.status == JobStatus.FAILED_PERMANENT
    assert db.get(ContentPost, post.id).status == PostStatus.FAILED
    # The accounts list tells the customer to reconnect; the frontend maps ACTION_REQUIRED to EXPIRED.
    listed = next(a for a in _list(client, alice) if a["id"] == account_id)
    assert listed["status"] == "ACTION_REQUIRED"
    assert listed["last_error_code"] == "TOKEN_EXPIRED"


def test_reconnect_after_expiry_restores_publishing_eligibility(client, db):
    alice = _customer(client, "alice11@example.com")
    with override_connectors(IdentityConnector()):
        account_id = _connect(client, alice, "alice")
        account = db.get(SocialAccount, account_id)
        account.status = AccountStatus.ACTION_REQUIRED
        account.last_error_code = "TOKEN_EXPIRED"
        db.commit()
        _connect(client, alice, "alice")
    db.expire_all()
    account = db.get(SocialAccount, account_id)
    assert account.status == AccountStatus.CONNECTED
    assert account.last_error_code is None


def test_token_expiry_timestamps_are_timezone_aware():
    # Guards the expiry comparison used by the worker: a naive datetime would raise at runtime.
    assert TokenSet(access_token="x", expires_at=datetime.now(UTC)).expires_at.tzinfo is not None
