"""X connector tests.

MOCK TESTS. X is mocked with httpx.MockTransport. They prove that PostWave sends the documented requests and
handles the documented responses. They do not prove that X accepts a real login or a real post, and they do not
prove any billing behaviour. Live verification is reported separately.
"""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select

from app.core.time import utcnow
from app.domain.enums import AccountStatus, JobStatus
from app.integrations.base import (
    ProviderAmbiguous,
    ProviderAuthError,
    ProviderRateLimited,
    ProviderRejected,
    PublishRequest,
    TokenSet,
    UnsupportedCapability,
)
from app.integrations.meta.setup import register_configured_connectors
from app.integrations.registry import get_connector, override_connectors
from app.integrations.status import provider_statuses
from app.integrations.x.connector import XConnector
from app.models import PublishingJob, SocialAccount
from app.models.base import new_id
from app.publishing import worker
from app.services import accounts, approvals, content, scheduling
from app.services.auth import signup

CLIENT_ID = "x-test-client"
CLIENT_SECRET = "x-test-secret-not-real"
USER_ID = "2244994945"
TWEET_ID = "1850000000000000001"
SCHEDULE_AT = utcnow().replace(microsecond=0) + timedelta(hours=1)
AFTER = SCHEDULE_AT + timedelta(seconds=5)


class FakeX:
    """Scriptable X API. Records every request so tests can assert what was sent."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.token_scope: str | None = "tweet.read tweet.write users.read offline.access"
        self.token_has_refresh = True
        self.create_status = 201
        self.create_body: dict | None = {"data": {"id": TWEET_ID, "text": "hello x"}}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if request.method == "POST" and path == "/2/oauth2/token":
            body: dict = {"access_token": "x-access-1", "expires_in": 7200, "token_type": "bearer"}
            if self.token_has_refresh:
                body["refresh_token"] = "x-refresh-2"
            if self.token_scope is not None:
                body["scope"] = self.token_scope
            return httpx.Response(200, json=body)
        if request.method == "GET" and path == "/2/users/me":
            return httpx.Response(200, json={"data": {"id": USER_ID, "name": "Ada", "username": "ada"}})
        if request.method == "POST" and path == "/2/tweets":
            if self.create_body is None:
                return httpx.Response(self.create_status)
            return httpx.Response(self.create_status, json=self.create_body)
        if request.method == "GET" and path == f"/2/tweets/{TWEET_ID}":
            return httpx.Response(200, json={"data": {"id": TWEET_ID, "text": "hello x"}})
        return httpx.Response(404, json={"title": "Not Found", "detail": "not scripted"})


@pytest.fixture()
def fake():
    return FakeX()


@pytest.fixture()
def connector(fake):
    return XConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(fake))


def _form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


def _json_body(request: httpx.Request) -> dict:
    return json.loads(request.content.decode())


# --- connect -----------------------------------------------------------------------------------
def test_authorize_url_uses_pkce_s256_and_the_documented_scopes(connector):
    url = connector.authorize_url(state="s-1", code_challenge="chal", redirect_uri="https://api.example.com/cb")
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.netloc == "x.com"
    assert query["code_challenge"] == ["chal"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["tweet.read tweet.write users.read offline.access"]
    assert query["state"] == ["s-1"]
    assert CLIENT_SECRET not in url


def test_code_exchange_sends_the_verifier_and_basic_client_auth(connector, fake):
    tokens = connector.exchange_code(code="auth-code", code_verifier="ver-1", redirect_uri="https://api.example.com/cb")
    assert tokens.access_token == "x-access-1"
    assert tokens.refresh_token == "x-refresh-2"
    assert tokens.expires_at is not None and tokens.expires_at > utcnow() + timedelta(hours=1)
    request = fake.calls[0]
    form = _form(request)
    assert form["grant_type"] == "authorization_code"
    assert form["code"] == "auth-code"
    assert form["code_verifier"] == "ver-1"
    expected = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    assert request.headers["Authorization"] == f"Basic {expected}"


def test_connection_is_refused_when_tweet_write_is_not_granted(connector, fake):
    fake.token_scope = "tweet.read users.read offline.access"
    with pytest.raises(ProviderRejected) as raised:
        connector.exchange_code(code="c", code_verifier="v", redirect_uri="https://api.example.com/cb")
    assert "permission to post" in raised.value.message


def test_code_exchange_without_a_refresh_token_asks_for_reconnect(connector, fake):
    fake.token_has_refresh = False
    with pytest.raises(ProviderAuthError):
        connector.exchange_code(code="c", code_verifier="v", redirect_uri="https://api.example.com/cb")


def test_refresh_sends_the_grant_and_stores_the_rotated_refresh_token(connector, fake):
    tokens = connector.refresh_token("x-refresh-1")
    assert tokens.access_token == "x-access-1"
    assert tokens.refresh_token == "x-refresh-2"  # the old refresh token is single-use and is replaced
    form = _form(fake.calls[-1])
    assert form["grant_type"] == "refresh_token"
    assert form["refresh_token"] == "x-refresh-1"


def test_refresh_without_a_new_refresh_token_asks_for_reconnect(connector, fake):
    fake.token_has_refresh = False
    with pytest.raises(ProviderAuthError):
        connector.refresh_token("x-refresh-1")


def test_account_comes_from_users_me(connector):
    account = connector.get_account("x-access-1")
    assert account.provider_account_id == USER_ID
    assert account.display_name == "Ada"
    assert account.handle == "@ada"


def test_revoke_and_idempotency_lookup_are_explicitly_unsupported(connector):
    with pytest.raises(UnsupportedCapability):
        connector.revoke("x-access-1")
    with pytest.raises(UnsupportedCapability):
        connector.find_by_idempotency_key("x-access-1", USER_ID, "key-1")


# --- publishing --------------------------------------------------------------------------------
def _publish(connector, body="hello x"):
    return connector.publish("x-access-1", USER_ID, PublishRequest(body=body, idempotency_key="key-1"))


def test_text_post_is_sent_as_the_user_with_json_text(connector, fake):
    result = _publish(connector, body="hello x")
    assert result.provider_post_id == TWEET_ID
    assert result.provider_post_url == f"https://x.com/i/web/status/{TWEET_ID}"
    request = fake.calls[-1]
    assert request.url.path == "/2/tweets"
    assert request.headers["Authorization"] == "Bearer x-access-1"
    assert _json_body(request) == {"text": "hello x"}


def test_success_without_a_tweet_id_is_ambiguous(connector, fake):
    fake.create_body = {"data": {}}
    with pytest.raises(ProviderAmbiguous):
        _publish(connector)


def test_server_error_after_the_create_is_ambiguous_never_a_retry(connector, fake):
    fake.create_status = 500
    fake.create_body = {"title": "boom"}
    with pytest.raises(ProviderAmbiguous):
        _publish(connector)


def test_timeout_on_the_create_is_ambiguous(fake):
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    conn = XConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(timeout))
    with pytest.raises(ProviderAmbiguous):
        _publish(conn)


def test_rate_limit_is_reported_as_rate_limited(fake):
    def limited(request):
        return httpx.Response(429, headers={"retry-after": "900"}, json={"detail": "Too Many Requests"})

    conn = XConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(limited))
    with pytest.raises(ProviderRateLimited) as raised:
        _publish(conn)
    assert raised.value.retry_after == 900


def test_unauthorized_token_asks_for_reconnect(fake):
    def unauthorized(request):
        return httpx.Response(401, json={"title": "Unauthorized", "detail": "Unauthorized"})

    conn = XConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(unauthorized))
    with pytest.raises(ProviderAuthError):
        _publish(conn)


def test_forbidden_is_a_rejection_not_a_retry(fake):
    def forbidden(request):
        return httpx.Response(403, json={"detail": "client-not-enrolled"})

    conn = XConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(forbidden))
    with pytest.raises(ProviderRejected) as raised:
        _publish(conn)
    assert "client-not-enrolled" in raised.value.message


def test_media_is_refused_before_any_call(connector, fake):
    with pytest.raises(ProviderRejected):
        connector.publish(
            "x-access-1",
            USER_ID,
            PublishRequest(
                body="x", idempotency_key="k", media_url="https://res.example.com/a.jpg", media_type="IMAGE"
            ),
        )
    assert fake.calls == []


def test_status_confirms_the_post_exists(connector):
    status = connector.get_publish_status("x-access-1", TWEET_ID)
    assert status.state == "PUBLISHED"


# --- registration and owner status (mock settings) ----------------------------------------------
def _settings(**overrides):
    base = dict(
        meta_app_id="",
        meta_app_secret="",
        meta_graph_version="v21.0",
        instagram_app_id="",
        instagram_app_secret="",
        instagram_graph_version="v27.0",
        threads_app_id="",
        threads_app_secret="",
        linkedin_client_id="",
        linkedin_client_secret="",
        x_client_id="",
        x_client_secret="",
        provider_review_status="",
        public_api_url="https://api.example.com",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_x_is_registered_only_when_its_own_credentials_are_set(monkeypatch):
    with override_connectors():
        monkeypatch.setattr("app.integrations.meta.setup.get_settings", lambda: _settings())
        assert "X" not in register_configured_connectors()
        assert get_connector("X") is None

        monkeypatch.setattr(
            "app.integrations.meta.setup.get_settings",
            lambda: _settings(x_client_id=CLIENT_ID, x_client_secret=CLIENT_SECRET),
        )
        assert "X" in register_configured_connectors()
        assert isinstance(get_connector("X"), XConnector)


def test_owner_status_shows_x_not_configured_until_credentials_exist():
    rows = {r["platform"]: r for r in provider_statuses(_settings(), set(), lambda p: f"cb/{p}")}
    assert rows["X"]["state"] == "NOT_CONFIGURED"
    assert rows["X"]["connection_test"] is None
    assert rows["X"]["last_verified_at"] is None

    ready = _settings(x_client_id=CLIENT_ID, x_client_secret=CLIENT_SECRET)
    rows = {r["platform"]: r for r in provider_statuses(ready, {"X"}, lambda p: f"cb/{p}")}
    assert rows["X"]["state"] == "UNVERIFIED"
    assert "tweet.write" in rows["X"]["required_permissions"]


# --- end to end through the publishing worker (mock HTTP) --------------------------------------
@pytest.fixture()
def workspace(db):
    user, ws = signup(db, email="x@example.com", password="long-enough-pw", name="X", workspace_name="X WS")
    db.commit()
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform="X",
        provider_account_id=USER_ID,
        display_name="Ada",
        handle="@ada",
        scopes="tweet.read tweet.write users.read offline.access",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=ws.created_by_id,
    )
    db.add(account)
    db.flush()
    # No expiry on the stored token, so the worker does not refresh it during this test.
    accounts.store_tokens(
        db, account, TokenSet(access_token="x-access-1", refresh_token="x-refresh-2", expires_at=None), utcnow()
    )
    db.commit()
    return user, ws, account


def test_scheduled_x_post_publishes_through_the_worker(db, workspace, connector, fake):
    user, ws, account = workspace
    with override_connectors(connector):
        post = content.create_post(
            db, user_id=user.id, workspace_id=ws.id, body="Scheduled to X", account_ids=[account.id], timezone="UTC"
        )
        approvals.submit(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
        approvals.approve(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, version_number=1, comment=None)
        scheduling.schedule(
            db, user_id=user.id, workspace_id=ws.id, post_id=post.id, scheduled_at=SCHEDULE_AT, now=utcnow()
        )
        worker.run_once(db, now=AFTER, worker_id="x-test")

    db.expire_all()
    job = db.scalars(select(PublishingJob).where(PublishingJob.post_id == post.id)).one()
    assert job.status == JobStatus.SUCCEEDED
    assert job.provider_post_id == TWEET_ID
    assert _json_body(fake.calls[-1]) == {"text": "Scheduled to X"}
