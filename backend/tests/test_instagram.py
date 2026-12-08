"""Instagram (Instagram API with Instagram Login) tests.

Meta is mocked with httpx.MockTransport. Every test here is a MOCK test: it proves that PostWave
handles the documented request and response shapes correctly. None of them proves that Instagram
accepts a real login or a real publish. Live verification is reported separately.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import Unprocessable
from app.core.time import utcnow
from app.domain.enums import AccountStatus, JobStatus, PostStatus
from app.domain.platform_rules import media_type_for_url
from app.integrations import registry
from app.integrations.base import (
    ProviderAmbiguous,
    ProviderAuthError,
    ProviderPending,
    ProviderRejected,
    ProviderTransient,
    PublishRequest,
    UnsupportedCapability,
)
from app.integrations.instagram.connector import REFRESH_WINDOW, InstagramBusinessConnector
from app.integrations.meta.setup import register_configured_connectors
from app.integrations.registry import override_connectors
from app.models import ContentPost, PublishingJob, SocialAccount, WorkspaceMember
from app.models.base import new_id
from app.publishing import worker
from app.security.vault import get_vault
from app.services import accounts, approvals, content, scheduling
from app.services.auth import signup
from tests.fakes import owned_media

APP_ID = "17890000000000001"
APP_SECRET = "instagram-test-secret-not-real"
REDIRECT = "https://api.example.com/api/oauth/instagram/callback"
VERSION = "v27.0"
IG_ID = "17841400000000001"
SCHEDULE_AT = utcnow().replace(microsecond=0) + timedelta(hours=1)
PERMS = "instagram_business_basic,instagram_business_content_publish"


def _json(data, status=200):
    return httpx.Response(status, json=data)


class FakeMeta:
    """Scriptable Meta. Records every call so tests can assert exactly what was sent."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.bearer: list[str | None] = []
        self.forms: dict[str, dict[str, str]] = {}
        self.create_count = 0
        self.publish_count = 0
        self.refresh_count = 0
        self.status_sequence: list[str] = []
        self.default_status = "FINISHED"
        self.create_response: Callable[[httpx.Request], httpx.Response] | None = None
        self.publish_response: Callable[[httpx.Request], httpx.Response] | None = None
        self.status_response: Callable[[httpx.Request], httpx.Response] | None = None
        self.me: dict = {"user_id": IG_ID, "username": "brand", "name": "Brand", "account_type": "BUSINESS"}
        self.permissions = PERMS
        self.refresh_expires_in = 5_183_944
        self.long_token = "IG-LONG-TOKEN"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = re.sub(r"^/v\d+\.\d+", "", request.url.path)
        method = request.method
        self.calls.append((method, request.url.path))
        self.bearer.append(request.headers.get("authorization"))
        body = request.content.decode() if method == "POST" else ""
        form = {k: v[0] for k, v in parse_qs(body).items()} if body else {}
        if method == "POST" and path == "/oauth/access_token":
            self.forms["token"] = form
            return _json({"data": [{"access_token": "IG-SHORT", "user_id": IG_ID, "permissions": self.permissions}]})
        if method == "GET" and path == "/access_token":
            return _json({"access_token": self.long_token, "token_type": "bearer", "expires_in": 5_183_944})
        if method == "GET" and path == "/refresh_access_token":
            self.refresh_count += 1
            return _json(
                {"access_token": "IG-REFRESHED", "token_type": "bearer", "expires_in": self.refresh_expires_in}
            )
        if method == "GET" and path == "/me":
            return _json(self.me)
        if method == "POST" and path.endswith("/media"):
            self.create_count += 1
            self.forms["create"] = form
            if self.create_response is not None:
                return self.create_response(request)
            return _json({"id": f"CONTAINER-{self.create_count}"})
        if method == "GET" and path.startswith("/CONTAINER-"):
            if self.status_response is not None:
                return self.status_response(request)
            status = self.status_sequence.pop(0) if self.status_sequence else self.default_status
            return _json({"id": path.rsplit("/", 1)[-1], "status_code": status})
        if method == "POST" and path.endswith("/media_publish"):
            self.publish_count += 1
            self.forms["publish"] = form
            if self.publish_response is not None:
                return self.publish_response(request)
            return _json({"id": f"MEDIA-{self.publish_count}"})
        return _json({"error": {"message": f"unexpected {method} {path}", "code": 100}}, 400)


def _connector(meta: FakeMeta) -> InstagramBusinessConnector:
    return InstagramBusinessConnector(
        app_id=APP_ID, app_secret=APP_SECRET, graph_version=VERSION, transport=httpx.MockTransport(meta)
    )


def _graph_error(code, message="boom", status=400):
    return _json({"error": {"message": message, "type": "OAuthException", "code": code}}, status)


# ==============================================================================================
# Connector: authorization and token exchange (mocked)
# ==============================================================================================
def test_authorize_url_uses_instagram_login_and_only_instagram_scopes():
    url = _connector(FakeMeta()).authorize_url(state="s-1", code_challenge="x", redirect_uri=REDIRECT)
    parsed = urlparse(url)
    assert parsed.netloc == "www.instagram.com" and parsed.path == "/oauth/authorize"
    q = parse_qs(parsed.query)
    assert q["client_id"] == [APP_ID]
    assert q["redirect_uri"] == [REDIRECT]
    assert q["state"] == ["s-1"]
    assert q["response_type"] == ["code"]
    assert q["scope"] == ["instagram_business_basic,instagram_business_content_publish"]
    assert "facebook" not in url.lower() and "pages_" not in url


def test_exchange_returns_a_long_lived_token_and_the_granted_scopes():
    meta = FakeMeta()
    tokens = _connector(meta).exchange_code(code="CODE", code_verifier="ignored", redirect_uri=REDIRECT)
    assert tokens.access_token == "IG-LONG-TOKEN"
    assert tokens.refresh_token == "IG-LONG-TOKEN"  # Instagram refreshes the long-lived token itself
    assert tokens.expires_at is not None and tokens.expires_at > utcnow() + timedelta(days=50)
    assert set(tokens.scopes) == {"instagram_business_basic", "instagram_business_content_publish"}


def test_exchange_sends_the_secret_only_server_side_and_strips_the_fragment():
    meta = FakeMeta()
    _connector(meta).exchange_code(code="CODE#_", code_verifier="v", redirect_uri=REDIRECT)
    form = meta.forms["token"]
    assert form["code"] == "CODE"
    assert form["grant_type"] == "authorization_code"
    assert form["client_secret"] == APP_SECRET
    assert form["redirect_uri"] == REDIRECT


def test_exchange_refuses_when_publish_permission_was_not_granted():
    meta = FakeMeta()
    meta.permissions = "instagram_business_basic"
    with pytest.raises(ProviderRejected) as raised:
        _connector(meta).exchange_code(code="CODE", code_verifier="v", redirect_uri=REDIRECT)
    assert "instagram_business_content_publish" in raised.value.message


def test_exchange_refuses_when_meta_does_not_state_the_permissions():
    def handler(request: httpx.Request) -> httpx.Response:
        return _json({"data": [{"access_token": "IG-SHORT", "user_id": IG_ID}]})

    connector = InstagramBusinessConnector(
        app_id=APP_ID, app_secret=APP_SECRET, graph_version=VERSION, transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderRejected):
        connector.exchange_code(code="CODE", code_verifier="v", redirect_uri=REDIRECT)


def test_invalid_authorization_code_from_the_token_endpoint_is_rejected():
    def handler(request: httpx.Request) -> httpx.Response:
        return _json({"error_type": "OAuthException", "code": 400, "error_message": "Matching code was not found"}, 400)

    connector = InstagramBusinessConnector(
        app_id=APP_ID, app_secret=APP_SECRET, graph_version=VERSION, transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderRejected) as raised:
        connector.exchange_code(code="BAD", code_verifier="v", redirect_uri=REDIRECT)
    assert "Matching code" in raised.value.message


def test_provider_outage_during_exchange_is_transient_not_a_connection():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    connector = InstagramBusinessConnector(
        app_id=APP_ID, app_secret=APP_SECRET, graph_version=VERSION, transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderTransient):
        connector.exchange_code(code="CODE", code_verifier="v", redirect_uri=REDIRECT)


# ==============================================================================================
# Connector: account identity (mocked)
# ==============================================================================================
@pytest.mark.parametrize("account_type", ["BUSINESS", "MEDIA_CREATOR"])
def test_professional_accounts_are_accepted_with_their_real_identity(account_type):
    meta = FakeMeta()
    meta.me = {"user_id": IG_ID, "username": "brand", "name": "Brand Name", "account_type": account_type}
    info = _connector(meta).get_account("IG-LONG-TOKEN")
    assert info.provider_account_id == IG_ID
    assert info.display_name == "Brand Name"
    assert info.handle == "brand"
    assert info.account_type == account_type


def test_personal_accounts_are_refused():
    meta = FakeMeta()
    meta.me = {"user_id": IG_ID, "username": "person", "name": "Person", "account_type": "PERSONAL"}
    with pytest.raises(ProviderRejected) as raised:
        _connector(meta).get_account("IG-LONG-TOKEN")
    assert "Business or Creator" in raised.value.message


def test_account_without_account_type_is_refused_rather_than_guessed():
    meta = FakeMeta()
    meta.me = {"user_id": IG_ID, "username": "brand"}
    with pytest.raises(ProviderRejected):
        _connector(meta).get_account("IG-LONG-TOKEN")


def test_account_without_identity_is_refused():
    meta = FakeMeta()
    meta.me = {"username": "brand", "account_type": "BUSINESS"}
    with pytest.raises(ProviderRejected):
        _connector(meta).get_account("IG-LONG-TOKEN")


# ==============================================================================================
# Connector: refresh and error mapping (mocked)
# ==============================================================================================
def test_refresh_returns_a_new_long_lived_token():
    meta = FakeMeta()
    tokens = _connector(meta).refresh_token("IG-LONG-TOKEN")
    assert tokens.access_token == "IG-REFRESHED"
    assert tokens.refresh_token == "IG-REFRESHED"
    assert tokens.expires_at is not None


def test_refresh_of_a_dead_token_is_an_auth_error_so_the_user_reconnects():
    def handler(request: httpx.Request) -> httpx.Response:
        return _graph_error(190, "Error validating access token", 400)

    connector = InstagramBusinessConnector(
        app_id=APP_ID, app_secret=APP_SECRET, graph_version=VERSION, transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderAuthError):
        connector.refresh_token("OLD")


def test_capabilities_are_declared_honestly():
    connector = _connector(FakeMeta())
    assert {"authorize_url", "exchange_code", "refresh_token", "get_account", "publish"} <= connector.CAPABILITIES
    # No idempotency lookup and no revoke: both are unsupported by this flow, and the worker handles that.
    with pytest.raises(UnsupportedCapability):
        connector.find_by_idempotency_key("t", IG_ID, "key")
    with pytest.raises(UnsupportedCapability):
        connector.revoke("t")


# ==============================================================================================
# Connector: publishing (mocked)
# ==============================================================================================
def _publish_request(**overrides) -> PublishRequest:
    values = {
        "body": "Caption text",
        "idempotency_key": "pub:p:v1:a",
        "media_url": "https://cdn.example.com/photo.jpg",
        "media_type": "IMAGE",
    }
    values.update(overrides)
    return PublishRequest(**values)


def test_image_publish_creates_one_container_then_publishes_it_once():
    meta = FakeMeta()
    result = _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request())
    assert result.provider_post_id == "MEDIA-1"
    assert meta.create_count == 1 and meta.publish_count == 1
    assert meta.forms["create"]["image_url"] == "https://cdn.example.com/photo.jpg"
    assert meta.forms["create"]["caption"] == "Caption text"
    assert meta.forms["publish"]["creation_id"] == "CONTAINER-1"
    assert meta.bearer[0] == "Bearer IG-LONG-TOKEN"


def test_video_publish_uses_reels_and_video_url():
    meta = FakeMeta()
    _connector(meta).publish(
        "IG-LONG-TOKEN",
        IG_ID,
        _publish_request(media_url="https://cdn.example.com/clip.mp4", media_type="VIDEO"),
    )
    assert meta.forms["create"]["media_type"] == "REELS"
    assert meta.forms["create"]["video_url"] == "https://cdn.example.com/clip.mp4"
    assert "image_url" not in meta.forms["create"]


def test_container_still_processing_returns_pending_with_its_id_and_does_not_publish():
    meta = FakeMeta()
    meta.status_sequence = ["IN_PROGRESS"]
    with pytest.raises(ProviderPending) as raised:
        _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request())
    assert raised.value.container_id == "CONTAINER-1"
    assert meta.publish_count == 0


def test_existing_container_is_reused_and_never_recreated():
    meta = FakeMeta()
    result = _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request(container_id="CONTAINER-OLD"))
    assert result.provider_post_id == "MEDIA-1"
    assert meta.create_count == 0
    assert meta.forms["publish"]["creation_id"] == "CONTAINER-OLD"


def test_container_with_error_status_is_rejected_and_not_published():
    meta = FakeMeta()
    meta.status_sequence = ["ERROR"]
    with pytest.raises(ProviderRejected):
        _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request())
    assert meta.publish_count == 0


def test_container_already_published_is_ambiguous_and_not_posted_again():
    meta = FakeMeta()
    meta.status_sequence = ["PUBLISHED"]
    with pytest.raises(ProviderAmbiguous):
        _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request(container_id="CONTAINER-9"))
    assert meta.publish_count == 0


def test_timeout_after_the_publish_request_is_ambiguous():
    meta = FakeMeta()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/media_publish"):
            raise httpx.ReadTimeout("slow", request=request)
        return meta(request)

    connector = InstagramBusinessConnector(
        app_id=APP_ID, app_secret=APP_SECRET, graph_version=VERSION, transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderAmbiguous):
        connector.publish("IG-LONG-TOKEN", IG_ID, _publish_request())


def test_server_error_on_the_publish_step_is_ambiguous_not_retried_blindly():
    meta = FakeMeta()
    meta.publish_response = lambda request: _graph_error(1, "internal", 500)
    with pytest.raises(ProviderAmbiguous):
        _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request())
    assert meta.publish_count == 1


def test_publish_success_without_a_media_id_is_ambiguous():
    meta = FakeMeta()
    meta.publish_response = lambda request: _json({})
    with pytest.raises(ProviderAmbiguous):
        _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request())


def test_container_creation_without_an_id_is_transient_and_nothing_is_posted():
    meta = FakeMeta()
    meta.create_response = lambda request: _json({})
    with pytest.raises(ProviderTransient):
        _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request())
    assert meta.publish_count == 0


def test_expired_token_during_status_check_is_an_auth_error():
    meta = FakeMeta()
    meta.status_response = lambda request: _graph_error(190, "Session has expired", 400)
    with pytest.raises(ProviderAuthError):
        _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request(container_id="CONTAINER-1"))


def test_media_rejected_by_meta_at_creation_is_a_permanent_rejection():
    meta = FakeMeta()
    meta.create_response = lambda request: _graph_error(9004, "Only JPEG images are supported", 400)
    with pytest.raises(ProviderRejected) as raised:
        _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request())
    assert "JPEG" in raised.value.message


def test_publish_without_media_is_refused_before_any_call():
    meta = FakeMeta()
    with pytest.raises(ProviderRejected):
        _connector(meta).publish("IG-LONG-TOKEN", IG_ID, _publish_request(media_url=None, media_type=None))
    assert meta.calls == []


# ==============================================================================================
# Stored tokens and logs
# ==============================================================================================
def test_stored_instagram_tokens_are_encrypted_at_rest(db):
    owner, ws = signup(db, email="ig-vault@example.com", password="long-enough-pw", name="V", workspace_name="V")
    db.commit()
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform="INSTAGRAM",
        provider_account_id=IG_ID,
        display_name="Brand",
        scopes="",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=owner.id,
    )
    db.add(account)
    db.flush()
    from app.integrations.base import TokenSet

    row = accounts.store_tokens(
        db, account, TokenSet(access_token="IG-LONG-TOKEN", refresh_token="IG-LONG-TOKEN"), utcnow()
    )
    db.commit()
    assert "IG-LONG-TOKEN" not in row.access_token_ct
    assert "IG-LONG-TOKEN" not in (row.refresh_token_ct or "")
    assert get_vault().decrypt(row.access_token_ct, context=f"oauth_token:{row.id}:access") == "IG-LONG-TOKEN"


# ==============================================================================================
# Worker end to end, with the real connector and mocked Meta
# ==============================================================================================
@pytest.fixture()
def team(db):
    owner, ws = signup(db, email="ig-owner@example.com", password="long-enough-pw", name="Owner", workspace_name="IG")
    db.commit()
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform="INSTAGRAM",
        provider_account_id=IG_ID,
        display_name="Brand",
        handle="brand",
        scopes="",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        connected_by_id=owner.id,
        owner_user_id=owner.id,
    )
    db.add(account)
    db.flush()
    from app.integrations.base import TokenSet

    accounts.store_tokens(
        db,
        account,
        TokenSet(access_token="IG-LONG-TOKEN", refresh_token="IG-LONG-TOKEN", expires_at=utcnow() + timedelta(days=50)),
        utcnow(),
    )
    db.commit()
    return {"owner": owner, "ws": ws, "account": account}


def _scheduled_instagram_post(db, team, *, media_url="https://cdn.example.com/photo.jpg", body="Hello Instagram"):
    owner, ws, account = team["owner"], team["ws"], team["account"]
    owned_media(db, user_id=owner.id, workspace_id=ws.id, url=media_url)
    post = content.create_post(
        db,
        user_id=owner.id,
        workspace_id=ws.id,
        body=body,
        account_ids=[account.id],
        timezone="UTC",
        media_url=media_url,
    )
    approvals.submit(db, user_id=owner.id, workspace_id=ws.id, post_id=post.id)
    approvals.approve(db, user_id=owner.id, workspace_id=ws.id, post_id=post.id, version_number=1, comment=None)
    scheduling.schedule(db, user_id=owner.id, workspace_id=ws.id, post_id=post.id, scheduled_at=SCHEDULE_AT)
    return post


def _job(db, post) -> PublishingJob:
    db.expire_all()
    return db.scalars(select(PublishingJob).where(PublishingJob.post_id == post.id)).one()


def _run(db, at):
    return worker.run_once(db, now=at, worker_id="ig-test", max_jobs=10)


@pytest.fixture()
def registered(db):
    """Use the real connector and a mocked Meta for the whole test, then restore the registry."""

    def install(meta: FakeMeta):
        return override_connectors(_connector(meta))

    return install


def test_scheduled_image_is_published_only_after_meta_confirms(db, team, registered):
    post = _scheduled_instagram_post(db, team)
    meta = FakeMeta()
    with registered(meta):
        _run(db, SCHEDULE_AT + timedelta(seconds=5))
    job = _job(db, post)
    db.expire_all()
    assert job.status == JobStatus.SUCCEEDED
    assert job.provider_post_id == "MEDIA-1"
    assert db.get(ContentPost, post.id).status == PostStatus.PUBLISHED


def test_processing_container_is_polled_and_never_recreated(db, team, registered):
    post = _scheduled_instagram_post(db, team)
    meta = FakeMeta()
    meta.status_sequence = ["IN_PROGRESS", "IN_PROGRESS"]
    with registered(meta):
        _run(db, SCHEDULE_AT + timedelta(seconds=5))
        job = _job(db, post)
        assert job.status == JobStatus.RETRY_WAIT
        assert job.provider_container_id == "CONTAINER-1"
        assert job.attempt_count == 0  # a processing poll does not use the retry budget
        assert meta.publish_count == 0
        _run(db, SCHEDULE_AT + timedelta(minutes=5))  # still IN_PROGRESS
        _run(db, SCHEDULE_AT + timedelta(minutes=10))  # now FINISHED
    job = _job(db, post)
    assert job.status == JobStatus.SUCCEEDED
    assert meta.create_count == 1, "the upload must happen once, however many polls it takes"
    assert meta.publish_count == 1


def test_expired_container_fails_permanently_and_nothing_is_published(db, team, registered):
    post = _scheduled_instagram_post(db, team)
    meta = FakeMeta()
    meta.status_sequence = ["EXPIRED"]
    with registered(meta):
        _run(db, SCHEDULE_AT + timedelta(seconds=5))
    job = _job(db, post)
    assert job.status == JobStatus.FAILED_PERMANENT
    assert meta.publish_count == 0


def test_ambiguous_publish_goes_to_review_and_is_not_repeated(db, team, registered):
    post = _scheduled_instagram_post(db, team)
    meta = FakeMeta()
    meta.publish_response = lambda request: _graph_error(1, "internal", 500)
    with registered(meta):
        _run(db, SCHEDULE_AT + timedelta(seconds=5))
        _run(db, SCHEDULE_AT + timedelta(hours=2))  # a later run must not send another publish
    job = _job(db, post)
    assert job.status == JobStatus.NEEDS_REVIEW
    assert meta.publish_count == 1
    assert db.get(ContentPost, post.id).status != PostStatus.PUBLISHED


def test_revoked_authorization_marks_the_account_for_reconnect(db, team, registered):
    post = _scheduled_instagram_post(db, team)
    meta = FakeMeta()
    meta.create_response = lambda request: _graph_error(190, "The user revoked the app", 400)
    with registered(meta):
        _run(db, SCHEDULE_AT + timedelta(seconds=5))
    job = _job(db, post)
    db.expire_all()
    account = db.get(SocialAccount, team["account"].id)
    assert job.status == JobStatus.FAILED_PERMANENT
    assert job.last_error_code == "TOKEN_EXPIRED"
    assert account.status == AccountStatus.ACTION_REQUIRED
    assert meta.publish_count == 0


def test_token_inside_the_refresh_window_is_refreshed_before_publishing(db, team, registered):
    from app.integrations.base import TokenSet

    accounts.store_tokens(
        db,
        db.get(SocialAccount, team["account"].id),
        TokenSet(access_token="IG-OLD", refresh_token="IG-OLD", expires_at=utcnow() + timedelta(days=3)),
        utcnow(),
    )
    db.commit()
    post = _scheduled_instagram_post(db, team)
    meta = FakeMeta()
    with registered(meta):
        _run(db, SCHEDULE_AT + timedelta(seconds=5))
    assert meta.refresh_count == 1
    # Call order: refresh, container create, status check, publish. The upload uses the new token.
    assert meta.calls[0][1].endswith("/refresh_access_token")
    assert meta.bearer[1] == "Bearer IG-REFRESHED"
    assert _job(db, post).status == JobStatus.SUCCEEDED


def test_token_outside_the_refresh_window_is_not_refreshed(db, team, registered):
    assert REFRESH_WINDOW == timedelta(days=7)
    post = _scheduled_instagram_post(db, team)  # the fixture token expires in 50 days
    meta = FakeMeta()
    with registered(meta):
        _run(db, SCHEDULE_AT + timedelta(seconds=5))
    assert meta.refresh_count == 0
    assert _job(db, post).status == JobStatus.SUCCEEDED


def test_owner_removed_from_workspace_means_no_call_to_meta(db, team, registered):
    post = _scheduled_instagram_post(db, team)
    membership = db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == team["ws"].id, WorkspaceMember.user_id == team["owner"].id
        )
    )
    db.delete(membership)
    db.commit()
    meta = FakeMeta()
    with registered(meta):
        _run(db, SCHEDULE_AT + timedelta(seconds=5))
    job = _job(db, post)
    assert job.status == JobStatus.FAILED_PERMANENT
    assert job.last_error_code == "ACCOUNT_OWNER_UNAVAILABLE"
    assert meta.calls == []


def test_access_token_is_never_written_to_logs(db, team, registered, caplog):
    _scheduled_instagram_post(db, team)
    meta = FakeMeta()
    meta.create_response = lambda request: _graph_error(190, "Session has expired", 400)
    with caplog.at_level(logging.DEBUG), registered(meta):
        _run(db, SCHEDULE_AT + timedelta(seconds=5))
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "IG-LONG-TOKEN" not in logged and "IG-SHORT" not in logged


# ==============================================================================================
# Registration and configuration
# ==============================================================================================
@pytest.fixture()
def clean_registry(monkeypatch):
    saved = dict(registry._connectors)
    registry._connectors.clear()
    yield monkeypatch
    registry._connectors.clear()
    registry._connectors.update(saved)
    get_settings.cache_clear()


def test_instagram_registers_with_its_own_credentials_only(clean_registry):
    monkeypatch = clean_registry
    for name in ("META_APP_ID", "META_APP_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("INSTAGRAM_APP_ID", APP_ID)
    monkeypatch.setenv("INSTAGRAM_APP_SECRET", APP_SECRET)
    get_settings.cache_clear()
    assert register_configured_connectors() == ["INSTAGRAM"]
    assert registry.get_connector("FACEBOOK") is None
    assert isinstance(registry.get_connector("INSTAGRAM"), InstagramBusinessConnector)


def test_nothing_registers_without_credentials(clean_registry):
    monkeypatch = clean_registry
    for name in ("META_APP_ID", "META_APP_SECRET", "INSTAGRAM_APP_ID", "INSTAGRAM_APP_SECRET"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    assert register_configured_connectors() == []
    assert registry.get_connector("INSTAGRAM") is None


def test_instagram_id_and_secret_must_be_set_together(clean_registry, monkeypatch):
    from pydantic import ValidationError

    from app.core.config import Settings

    monkeypatch.setenv("INSTAGRAM_APP_ID", APP_ID)
    monkeypatch.delenv("INSTAGRAM_APP_SECRET", raising=False)
    with pytest.raises(ValidationError):
        Settings()


# ==============================================================================================
# Content rules for media and captions
# ==============================================================================================
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://cdn.example.com/a.jpg", "IMAGE"),
        ("https://cdn.example.com/A.JPEG", "IMAGE"),
        ("https://cdn.example.com/clip.mp4", "VIDEO"),
        ("https://cdn.example.com/clip.mov?x=1", "VIDEO"),
    ],
)
def test_supported_media_urls_are_classified(url, expected):
    assert media_type_for_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://cdn.example.com/a.jpg",  # not https
        "https://user:pw@cdn.example.com/a.jpg",  # credentials in URL
        "https://cdn.example.com/a.png",  # not JPEG
        "https://cdn.example.com/a.gif",
        "https://cdn.example.com/a b.jpg",  # spaces
        "https:///a.jpg",
    ],
)
def test_unsupported_media_urls_are_refused(url):
    with pytest.raises(Unprocessable):
        media_type_for_url(url)


def test_instagram_post_without_media_is_refused(db, team):
    with pytest.raises(Unprocessable) as raised:
        content.create_post(
            db,
            user_id=team["owner"].id,
            workspace_id=team["ws"].id,
            body="No picture",
            account_ids=[team["account"].id],
            timezone="UTC",
        )
    assert raised.value.code == "MEDIA_REQUIRED"


def test_instagram_caption_over_the_limit_is_refused(db, team):
    owned_media(db, user_id=team["owner"].id, workspace_id=team["ws"].id, url="https://cdn.example.com/a.jpg")
    with pytest.raises(Unprocessable) as raised:
        content.create_post(
            db,
            user_id=team["owner"].id,
            workspace_id=team["ws"].id,
            body="x" * 2201,
            account_ids=[team["account"].id],
            timezone="UTC",
            media_url="https://cdn.example.com/a.jpg",
        )
    assert raised.value.code == "CAPTION_TOO_LONG"


def test_media_is_refused_for_platforms_that_cannot_publish_it_yet(db, team):
    owned_media(db, user_id=team["owner"].id, workspace_id=team["ws"].id, url="https://cdn.example.com/a.jpg")
    facebook = SocialAccount(
        id=new_id(),
        workspace_id=team["ws"].id,
        platform="FACEBOOK",
        provider_account_id="page-1",
        display_name="Page",
        scopes="",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=team["owner"].id,
    )
    db.add(facebook)
    db.commit()
    with pytest.raises(Unprocessable) as raised:
        content.create_post(
            db,
            user_id=team["owner"].id,
            workspace_id=team["ws"].id,
            body="Text plus picture",
            account_ids=[facebook.id],
            timezone="UTC",
            media_url="https://cdn.example.com/a.jpg",
        )
    assert raised.value.code == "MEDIA_NOT_SUPPORTED"


def test_media_url_is_stored_on_the_version_and_returned_in_the_post(db, team):
    owned_media(db, user_id=team["owner"].id, workspace_id=team["ws"].id, url="https://cdn.example.com/a.jpg")
    post = content.create_post(
        db,
        user_id=team["owner"].id,
        workspace_id=team["ws"].id,
        body="With picture",
        account_ids=[team["account"].id],
        timezone="UTC",
        media_url="https://cdn.example.com/a.jpg",
    )
    version = content.current_version(db, post)
    assert version.media_url == "https://cdn.example.com/a.jpg"
    assert version.media_type == "IMAGE"
