"""Threads connector tests.

MOCK TESTS. Threads is mocked with httpx.MockTransport. They prove that PostWave sends the documented
requests and handles the documented responses. They do not prove that Threads accepts a real login or
a real publish. Live verification is reported separately.
"""

from __future__ import annotations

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
    ProviderPending,
    ProviderRejected,
    PublishRequest,
    TokenSet,
    UnsupportedCapability,
)
from app.integrations.meta.setup import register_configured_connectors
from app.integrations.registry import get_connector, override_connectors
from app.integrations.status import provider_statuses
from app.integrations.threads.connector import ThreadsConnector
from app.models import PublishingJob, SocialAccount
from app.models.base import new_id
from app.publishing import worker
from app.services import accounts, approvals, content, scheduling
from app.services.auth import signup

APP_ID = "1001"
APP_SECRET = "threads-test-secret-not-real"
USER_ID = "17841400000000099"
CONTAINER = "container-1"
SCHEDULE_AT = utcnow().replace(microsecond=0) + timedelta(hours=1)
AFTER = SCHEDULE_AT + timedelta(seconds=5)


def _form(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


class FakeThreads:
    """Scriptable Threads API. Records every request so tests can assert what was sent."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.container_status = "FINISHED"
        self.publish_status_code = 200
        self.create_error: Exception | None = None
        self.container_ids = iter([CONTAINER, "container-2", "container-3"])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if request.method == "POST" and path == "/oauth/access_token":
            return httpx.Response(200, json={"access_token": "short-1", "user_id": USER_ID})
        if request.method == "GET" and path == "/access_token":
            return httpx.Response(200, json={"access_token": "long-1", "expires_in": 5183944})
        if request.method == "GET" and path == "/refresh_access_token":
            return httpx.Response(200, json={"access_token": "long-2", "expires_in": 5183944})
        if request.method == "GET" and path == "/v1.0/me":
            return httpx.Response(200, json={"id": USER_ID, "username": "brand", "name": "Brand"})
        if request.method == "POST" and path == f"/v1.0/{USER_ID}/threads":
            if self.create_error is not None:
                raise self.create_error
            return httpx.Response(200, json={"id": next(self.container_ids)})
        if request.method == "GET" and path.startswith("/v1.0/container-"):
            return httpx.Response(200, json={"status": self.container_status})
        if request.method == "POST" and path == f"/v1.0/{USER_ID}/threads_publish":
            if self.publish_status_code != 200:
                return httpx.Response(self.publish_status_code, json={"error": {"message": "boom", "code": 2}})
            return httpx.Response(200, json={"id": "media-1"})
        if request.method == "GET" and path == "/v1.0/media-1":
            return httpx.Response(200, json={"id": "media-1", "permalink": "https://www.threads.com/@brand/post/x"})
        return httpx.Response(404, json={"error": {"message": "not scripted", "code": 100}})

    def paths(self, method: str) -> list[str]:
        return [r.url.path for r in self.calls if r.method == method]


@pytest.fixture()
def fake():
    return FakeThreads()


@pytest.fixture()
def connector(fake):
    return ThreadsConnector(app_id=APP_ID, app_secret=APP_SECRET, transport=httpx.MockTransport(fake))


def _publish(connector, **kwargs):
    request = PublishRequest(body=kwargs.pop("body", "hello"), idempotency_key="key-1", **kwargs)
    return connector.publish("token", USER_ID, request)


# --- connect -----------------------------------------------------------------------------------
def test_authorize_url_requests_only_the_threads_scopes(connector):
    url = connector.authorize_url(state="s-1", code_challenge="c", redirect_uri="https://api.example.com/cb")
    query = parse_qs(urlparse(url).query)
    assert urlparse(url).netloc == "threads.com"
    assert query["client_id"] == [APP_ID]
    assert query["scope"] == ["threads_basic,threads_content_publish"]
    assert query["state"] == ["s-1"]
    assert APP_SECRET not in url


def test_exchange_code_gets_a_long_lived_token_and_an_expiry(connector, fake):
    tokens = connector.exchange_code(code="auth-code", code_verifier="v", redirect_uri="https://api.example.com/cb")
    assert tokens.access_token == "long-1"
    assert tokens.refresh_token == "long-1"  # same value in both slots, as the API has no separate refresh token
    assert tokens.expires_at is not None and tokens.expires_at > utcnow() + timedelta(days=50)
    short_call = _form(fake.calls[0])
    assert short_call["grant_type"] == "authorization_code"
    assert short_call["code"] == "auth-code"
    assert short_call["client_secret"] == APP_SECRET
    assert parse_qs(urlparse(str(fake.calls[1].url)).query)["grant_type"] == ["th_exchange_token"]


def test_refresh_uses_the_documented_grant(connector, fake):
    tokens = connector.refresh_token("long-1")
    assert tokens.access_token == "long-2"
    query = parse_qs(urlparse(str(fake.calls[-1].url)).query)
    assert query["grant_type"] == ["th_refresh_token"]


def test_provider_rejection_on_code_exchange_is_mapped_not_echoed(fake):
    def reject(request):
        return httpx.Response(400, json={"error_type": "OAuthException", "code": 400, "error_message": "bad code"})

    conn = ThreadsConnector(app_id=APP_ID, app_secret=APP_SECRET, transport=httpx.MockTransport(reject))
    with pytest.raises(ProviderRejected) as raised:
        conn.exchange_code(code="x", code_verifier="v", redirect_uri="https://api.example.com/cb")
    assert "bad code" in raised.value.message


def test_account_id_is_read_as_a_string(connector):
    account = connector.get_account("long-1")
    assert account.provider_account_id == USER_ID
    assert account.handle == "@brand"
    assert account.display_name == "Brand"


def test_revoke_and_idempotency_lookup_are_explicitly_unsupported(connector):
    with pytest.raises(UnsupportedCapability):
        connector.revoke("long-1")
    with pytest.raises(UnsupportedCapability):
        connector.find_by_idempotency_key("long-1", USER_ID, "key-1")


# --- publishing --------------------------------------------------------------------------------
def test_text_post_creates_a_container_then_publishes_it(connector, fake):
    result = _publish(connector, body="hello threads")
    assert result.provider_post_id == "media-1"
    create = _form(fake.calls[0])
    assert create == {"media_type": "TEXT", "text": "hello threads"}
    assert fake.calls[0].headers["Authorization"] == "Bearer token"
    publish = _form(fake.calls[-1])
    assert publish == {"creation_id": CONTAINER}


def test_image_post_sends_the_public_https_url(connector, fake):
    _publish(connector, media_url="https://res.example.com/a.jpg", media_type="IMAGE")
    create = _form(fake.calls[0])
    assert create["media_type"] == "IMAGE"
    assert create["image_url"] == "https://res.example.com/a.jpg"


def test_plain_http_media_is_refused_before_any_call(connector, fake):
    with pytest.raises(ProviderRejected):
        _publish(connector, media_url="http://res.example.com/a.jpg", media_type="IMAGE")
    assert fake.calls == []


def test_container_still_processing_is_pending_and_the_retry_reuses_it(connector, fake):
    fake.container_status = "IN_PROGRESS"
    with pytest.raises(ProviderPending) as raised:
        _publish(connector, media_url="https://res.example.com/v.mp4", media_type="VIDEO")
    assert raised.value.container_id == CONTAINER
    creates_before = fake.paths("POST").count(f"/v1.0/{USER_ID}/threads")

    fake.container_status = "FINISHED"
    result = _publish(
        connector, container_id=raised.value.container_id, media_url="https://res.example.com/v.mp4", media_type="VIDEO"
    )
    assert result.provider_post_id == "media-1"
    assert fake.paths("POST").count(f"/v1.0/{USER_ID}/threads") == creates_before  # no second container


def test_failed_container_is_rejected_without_publishing(connector, fake):
    fake.container_status = "ERROR"
    with pytest.raises(ProviderRejected):
        _publish(connector)
    assert f"/v1.0/{USER_ID}/threads_publish" not in fake.paths("POST")


def test_timeout_while_creating_the_container_is_ambiguous(fake):
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    conn = ThreadsConnector(app_id=APP_ID, app_secret=APP_SECRET, transport=httpx.MockTransport(timeout))
    with pytest.raises(ProviderAmbiguous):
        _publish(conn)


def test_server_error_on_publish_is_ambiguous_never_a_retry(connector, fake):
    fake.publish_status_code = 500
    with pytest.raises(ProviderAmbiguous):
        _publish(connector)


def test_publish_success_without_id_is_ambiguous(fake):
    def no_id(request):
        if request.url.path.endswith("/threads_publish"):
            return httpx.Response(200, json={})
        return fake(request)

    conn = ThreadsConnector(app_id=APP_ID, app_secret=APP_SECRET, transport=httpx.MockTransport(no_id))
    with pytest.raises(ProviderAmbiguous):
        _publish(conn)


def test_status_reads_the_permalink(connector):
    status = connector.get_publish_status("long-1", "media-1")
    assert status.state == "PUBLISHED"
    assert status.provider_post_url == "https://www.threads.com/@brand/post/x"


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


def test_threads_is_registered_only_when_its_own_credentials_are_set(monkeypatch):
    with override_connectors():
        monkeypatch.setattr("app.integrations.meta.setup.get_settings", lambda: _settings())
        assert "THREADS" not in register_configured_connectors()
        assert get_connector("THREADS") is None

        monkeypatch.setattr(
            "app.integrations.meta.setup.get_settings",
            lambda: _settings(threads_app_id=APP_ID, threads_app_secret=APP_SECRET),
        )
        assert "THREADS" in register_configured_connectors()
        assert isinstance(get_connector("THREADS"), ThreadsConnector)


def test_owner_status_is_not_configured_until_threads_credentials_exist():
    rows = {r["platform"]: r for r in provider_statuses(_settings(), set(), lambda p: f"cb/{p}")}
    assert rows["THREADS"]["state"] == "NOT_CONFIGURED"
    assert rows["THREADS"]["connection_test"] is None
    assert rows["THREADS"]["last_verified_at"] is None

    ready = _settings(threads_app_id=APP_ID, threads_app_secret=APP_SECRET)
    rows = {r["platform"]: r for r in provider_statuses(ready, {"THREADS"}, lambda p: f"cb/{p}")}
    assert rows["THREADS"]["state"] == "UNVERIFIED"  # configured and registered, but not declared verified
    assert "threads_content_publish" in rows["THREADS"]["required_permissions"]


# --- end to end through the publishing worker (mock HTTP) --------------------------------------
@pytest.fixture()
def workspace(db):
    user, ws = signup(db, email="threads@example.com", password="long-enough-pw", name="T", workspace_name="Threads WS")
    db.commit()
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform="THREADS",
        provider_account_id=USER_ID,
        display_name="Brand",
        handle="@brand",
        scopes="threads_basic,threads_content_publish",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=ws.created_by_id,
    )
    db.add(account)
    db.flush()
    accounts.store_tokens(
        db, account, TokenSet(access_token="long-1", refresh_token="long-1", expires_at=None), utcnow()
    )
    db.commit()
    return user, ws, account


def test_scheduled_threads_post_publishes_through_the_worker(db, workspace, connector, fake):
    user, ws, account = workspace
    with override_connectors(connector):
        post = content.create_post(
            db,
            user_id=user.id,
            workspace_id=ws.id,
            body="Scheduled to Threads",
            account_ids=[account.id],
            timezone="UTC",
        )
        approvals.submit(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
        approvals.approve(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, version_number=1, comment=None)
        scheduling.schedule(
            db, user_id=user.id, workspace_id=ws.id, post_id=post.id, scheduled_at=SCHEDULE_AT, now=utcnow()
        )
        worker.run_once(db, now=AFTER, worker_id="threads-test")

    db.expire_all()
    job = db.scalars(select(PublishingJob).where(PublishingJob.post_id == post.id)).one()
    assert job.status == JobStatus.SUCCEEDED
    assert job.provider_post_id == "media-1"
    assert _form(fake.calls[0])["text"] == "Scheduled to Threads"
