"""LinkedIn connector tests.

MOCK TESTS. LinkedIn is mocked with httpx.MockTransport. They prove that PostWave sends the documented
requests and handles the documented responses. They do not prove that LinkedIn accepts a real login or a
real post. Live verification is reported separately.
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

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
from app.integrations.linkedin.connector import LINKEDIN_VERSION, LinkedInConnector
from app.integrations.meta.setup import register_configured_connectors
from app.integrations.registry import get_connector, override_connectors
from app.integrations.status import provider_statuses
from app.models import PublishingJob, SocialAccount
from app.models.base import new_id
from app.publishing import worker
from app.services import accounts, approvals, content, scheduling
from app.services.auth import signup

CLIENT_ID = "linkedin-test-client"
CLIENT_SECRET = "linkedin-test-secret-not-real"
MEMBER = "member-abc123"
POST_URN = "urn:li:share:6844785523593134080"
SCHEDULE_AT = utcnow().replace(microsecond=0) + timedelta(hours=1)
AFTER = SCHEDULE_AT + timedelta(seconds=5)


class FakeLinkedIn:
    """Scriptable LinkedIn. Records every request so tests can assert what was sent."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.token_scope: str | None = "openid profile w_member_social"
        self.post_status = 201
        self.post_headers: dict[str, str] = {"x-restli-id": POST_URN}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if request.method == "POST" and path == "/oauth/v2/accessToken":
            body = {"access_token": "li-token-1", "expires_in": 5184000}
            if self.token_scope is not None:
                body["scope"] = self.token_scope
            return httpx.Response(200, json=body)
        if request.method == "GET" and path == "/v2/userinfo":
            return httpx.Response(200, json={"sub": MEMBER, "name": "Ada Member"})
        if request.method == "POST" and path == "/rest/posts":
            return httpx.Response(self.post_status, headers=self.post_headers)
        if request.method == "GET" and path.startswith("/rest/posts/"):
            return httpx.Response(200, json={"id": POST_URN, "lifecycleState": "PUBLISHED"})
        return httpx.Response(404, json={"message": "not scripted", "status": 404})


@pytest.fixture()
def fake():
    return FakeLinkedIn()


@pytest.fixture()
def connector(fake):
    return LinkedInConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(fake))


def _json_body(request: httpx.Request) -> dict:
    return json.loads(request.content.decode())


# --- connect -----------------------------------------------------------------------------------
def test_authorize_url_requests_the_documented_scopes_without_the_secret(connector):
    url = connector.authorize_url(state="s-1", code_challenge="c", redirect_uri="https://api.example.com/cb")
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.netloc == "www.linkedin.com"
    assert query["response_type"] == ["code"]
    assert query["client_id"] == [CLIENT_ID]
    assert query["state"] == ["s-1"]
    assert query["scope"] == ["openid profile w_member_social"]
    assert CLIENT_SECRET not in url


def test_exchange_code_stores_a_60_day_token_and_no_refresh_token(connector, fake):
    tokens = connector.exchange_code(code="auth-code", code_verifier="v", redirect_uri="https://api.example.com/cb")
    assert tokens.access_token == "li-token-1"
    assert tokens.refresh_token is None
    assert tokens.expires_at is not None and tokens.expires_at > utcnow() + timedelta(days=59)
    form = parse_qs(fake.calls[0].content.decode())
    assert form["grant_type"] == ["authorization_code"]
    assert form["code"] == ["auth-code"]
    assert form["client_secret"] == [CLIENT_SECRET]


def test_connection_is_refused_when_the_granted_scopes_lack_posting(connector, fake):
    fake.token_scope = "openid profile"
    with pytest.raises(ProviderRejected) as raised:
        connector.exchange_code(code="c", code_verifier="v", redirect_uri="https://api.example.com/cb")
    assert "permission to post" in raised.value.message


def test_missing_scope_field_is_accepted_and_the_requested_scopes_recorded(connector, fake):
    fake.token_scope = None
    tokens = connector.exchange_code(code="c", code_verifier="v", redirect_uri="https://api.example.com/cb")
    assert "w_member_social" in tokens.scopes


def test_code_exchange_errors_map_to_the_taxonomy(fake):
    def auth_fail(request):
        return httpx.Response(401, json={"message": "Authorization code not found"})

    def bad_request(request):
        return httpx.Response(400, json={"error": "invalid_redirect_uri", "message": "redirect uri mismatch"})

    conn = LinkedInConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(auth_fail))
    with pytest.raises(ProviderAuthError):
        conn.exchange_code(code="x", code_verifier="v", redirect_uri="https://api.example.com/cb")
    conn = LinkedInConnector(
        client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(bad_request)
    )
    with pytest.raises(ProviderRejected) as raised:
        conn.exchange_code(code="x", code_verifier="v", redirect_uri="https://api.example.com/cb")
    assert "redirect uri mismatch" in raised.value.message


def test_account_comes_from_the_userinfo_subject(connector):
    account = connector.get_account("li-token-1")
    assert account.provider_account_id == MEMBER
    assert account.display_name == "Ada Member"
    assert account.account_type == "MEMBER"


def test_refresh_revoke_and_idempotency_lookup_are_explicitly_unsupported(connector):
    with pytest.raises(UnsupportedCapability):
        connector.refresh_token("anything")
    with pytest.raises(UnsupportedCapability):
        connector.revoke("li-token-1")
    with pytest.raises(UnsupportedCapability):
        connector.find_by_idempotency_key("li-token-1", MEMBER, "key-1")


# --- publishing --------------------------------------------------------------------------------
def _publish(connector, body="hello linkedin"):
    return connector.publish("li-token-1", MEMBER, PublishRequest(body=body, idempotency_key="key-1"))


def test_text_post_is_sent_as_the_member_with_the_required_headers(connector, fake):
    result = _publish(connector, body="hello linkedin")
    assert result.provider_post_id == POST_URN
    request = fake.calls[-1]
    assert request.url.path == "/rest/posts"
    assert request.headers["Authorization"] == "Bearer li-token-1"
    assert request.headers["X-Restli-Protocol-Version"] == "2.0.0"
    assert request.headers["Linkedin-Version"] == LINKEDIN_VERSION
    payload = _json_body(request)
    assert payload["author"] == f"urn:li:person:{MEMBER}"
    assert payload["commentary"] == "hello linkedin"
    assert payload["visibility"] == "PUBLIC"
    assert payload["lifecycleState"] == "PUBLISHED"


def test_success_without_a_post_urn_is_ambiguous(connector, fake):
    fake.post_headers = {}
    with pytest.raises(ProviderAmbiguous):
        _publish(connector)


def test_server_error_after_the_post_is_ambiguous_never_a_retry(connector, fake):
    def server_error(request):
        return httpx.Response(500, json={"message": "boom"})

    conn = LinkedInConnector(
        client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(server_error)
    )
    with pytest.raises(ProviderAmbiguous):
        _publish(conn)


def test_timeout_on_the_post_is_ambiguous(fake):
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    conn = LinkedInConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(timeout))
    with pytest.raises(ProviderAmbiguous):
        _publish(conn)


def test_rate_limit_is_reported_as_rate_limited(fake):
    def limited(request):
        return httpx.Response(429, headers={"retry-after": "120"}, json={"message": "slow down"})

    conn = LinkedInConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(limited))
    with pytest.raises(ProviderRateLimited) as raised:
        _publish(conn)
    assert raised.value.retry_after == 120


def test_expired_or_forbidden_token_asks_for_reconnect(fake):
    def forbidden(request):
        return httpx.Response(403, json={"message": "Not enough permissions"})

    conn = LinkedInConnector(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, transport=httpx.MockTransport(forbidden))
    with pytest.raises(ProviderAuthError):
        _publish(conn)


def test_media_is_refused_before_any_call(connector, fake):
    with pytest.raises(ProviderRejected):
        connector.publish(
            "li-token-1",
            MEMBER,
            PublishRequest(
                body="x", idempotency_key="k", media_url="https://res.example.com/a.jpg", media_type="IMAGE"
            ),
        )
    assert fake.calls == []


def test_status_reads_the_post_by_its_encoded_urn(connector, fake):
    status = connector.get_publish_status("li-token-1", POST_URN)
    assert status.state == "PUBLISHED"
    request = fake.calls[-1]
    assert unquote(request.url.raw_path.decode()).endswith(POST_URN)
    assert "urn%3Ali%3Ashare%3A" in request.url.raw_path.decode()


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


def test_linkedin_is_registered_only_when_its_own_credentials_are_set(monkeypatch):
    with override_connectors():
        monkeypatch.setattr("app.integrations.meta.setup.get_settings", lambda: _settings())
        assert "LINKEDIN" not in register_configured_connectors()
        assert get_connector("LINKEDIN") is None

        monkeypatch.setattr(
            "app.integrations.meta.setup.get_settings",
            lambda: _settings(linkedin_client_id=CLIENT_ID, linkedin_client_secret=CLIENT_SECRET),
        )
        assert "LINKEDIN" in register_configured_connectors()
        assert isinstance(get_connector("LINKEDIN"), LinkedInConnector)


def test_owner_status_shows_linkedin_not_configured_until_credentials_exist():
    rows = {r["platform"]: r for r in provider_statuses(_settings(), set(), lambda p: f"cb/{p}")}
    assert rows["LINKEDIN"]["state"] == "NOT_CONFIGURED"
    assert rows["LINKEDIN"]["connection_test"] is None
    assert rows["LINKEDIN"]["last_verified_at"] is None

    ready = _settings(linkedin_client_id=CLIENT_ID, linkedin_client_secret=CLIENT_SECRET)
    rows = {r["platform"]: r for r in provider_statuses(ready, {"LINKEDIN"}, lambda p: f"cb/{p}")}
    assert rows["LINKEDIN"]["state"] == "UNVERIFIED"
    assert "w_member_social" in rows["LINKEDIN"]["required_permissions"]


# --- end to end through the publishing worker (mock HTTP) --------------------------------------
@pytest.fixture()
def workspace(db):
    user, ws = signup(
        db, email="linkedin@example.com", password="long-enough-pw", name="L", workspace_name="LinkedIn WS"
    )
    db.commit()
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform="LINKEDIN",
        provider_account_id=MEMBER,
        display_name="Ada Member",
        handle=None,
        scopes="openid profile w_member_social",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=ws.created_by_id,
    )
    db.add(account)
    db.flush()
    accounts.store_tokens(
        db, account, TokenSet(access_token="li-token-1", refresh_token=None, expires_at=None), utcnow()
    )
    db.commit()
    return user, ws, account


def test_scheduled_linkedin_post_publishes_through_the_worker(db, workspace, connector, fake):
    user, ws, account = workspace
    with override_connectors(connector):
        post = content.create_post(
            db,
            user_id=user.id,
            workspace_id=ws.id,
            body="Scheduled to LinkedIn",
            account_ids=[account.id],
            timezone="UTC",
        )
        approvals.submit(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
        approvals.approve(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, version_number=1, comment=None)
        scheduling.schedule(
            db, user_id=user.id, workspace_id=ws.id, post_id=post.id, scheduled_at=SCHEDULE_AT, now=utcnow()
        )
        worker.run_once(db, now=AFTER, worker_id="linkedin-test")

    db.expire_all()
    job = db.scalars(select(PublishingJob).where(PublishingJob.post_id == post.id)).one()
    assert job.status == JobStatus.SUCCEEDED
    assert job.provider_post_id == POST_URN
    assert _json_body(fake.calls[-1])["commentary"] == "Scheduled to LinkedIn"
