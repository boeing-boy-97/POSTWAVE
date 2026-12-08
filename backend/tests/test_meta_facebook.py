"""Facebook Pages connector tests. Meta is mocked with httpx.MockTransport; no live calls are made."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.core.config import get_settings
from app.integrations import registry
from app.integrations.base import (
    ProviderAmbiguous,
    ProviderAuthError,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTransient,
    PublishRequest,
    UnsupportedCapability,
)
from app.integrations.meta.facebook import FacebookPagesConnector
from app.integrations.meta.graph import GraphClient, appsecret_proof
from app.integrations.meta.setup import register_configured_connectors

APP_ID = "1234567890"
APP_SECRET = "meta-test-secret-not-real"
REDIRECT = "https://app.example.com/api/oauth/facebook/callback"


def _connector(handler) -> FacebookPagesConnector:
    graph = GraphClient(app_secret=APP_SECRET, version="v21.0", transport=httpx.MockTransport(handler))
    return FacebookPagesConnector(app_id=APP_ID, app_secret=APP_SECRET, graph_version="v21.0", client=graph)


def _json(data, status=200, headers=None):
    return httpx.Response(status, json=data, headers=headers or {})


def _graph_error(code, message="boom", status=400, **extra):
    return _json({"error": {"message": message, "type": "OAuthException", "code": code, **extra}}, status)


def _oauth_handler(*, pages=None, permissions=None, short_token=None, long_token=None):
    """Routes the four calls the code exchange makes."""
    short_token = short_token or "fixture-short"
    long_token = long_token or "fixture-long"
    if permissions is None:
        permissions = [
            {"permission": "pages_show_list", "status": "granted"},
            {"permission": "pages_manage_posts", "status": "granted"},
        ]
    if pages is None:
        pages = [{"id": "page-42", "name": "Test Page", "access_token": "PAGE-TOKEN"}]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/oauth/access_token"):
            if request.url.params.get("grant_type") == "fb_exchange_token":
                return _json({"access_token": long_token, "token_type": "bearer"})
            return _json({"access_token": short_token, "token_type": "bearer"})
        if path.endswith("/me/permissions"):
            return _json({"data": permissions})
        if path.endswith("/me/accounts"):
            return _json({"data": pages})
        return _graph_error(100, "unexpected path " + path, 400)

    return handler


# --- authorize and code exchange ---------------------------------------------------------------


def test_authorize_url_uses_official_dialog_and_state():
    connector = _connector(lambda r: _json({}))
    url = connector.authorize_url(state="s-123", code_challenge="x", redirect_uri=REDIRECT)
    parsed = urlparse(url)
    assert parsed.netloc == "www.facebook.com" and parsed.path == "/v21.0/dialog/oauth"
    q = parse_qs(parsed.query)
    assert q["client_id"] == [APP_ID] and q["state"] == ["s-123"] and q["response_type"] == ["code"]
    assert "pages_manage_posts" in q["scope"][0]


def test_exchange_returns_page_token_and_never_expires_on_a_timer():
    connector = _connector(_oauth_handler())
    tokens = connector.exchange_code(code="auth-code", code_verifier="v", redirect_uri=REDIRECT)
    assert tokens.access_token == "PAGE-TOKEN"
    assert tokens.refresh_token is None and tokens.expires_at is None
    assert "pages_manage_posts" in tokens.scopes


def test_exchange_refuses_missing_permissions():
    connector = _connector(_oauth_handler(permissions=[{"permission": "pages_show_list", "status": "granted"}]))
    with pytest.raises(ProviderRejected, match="pages_manage_posts"):
        connector.exchange_code(code="c", code_verifier="v", redirect_uri=REDIRECT)


def test_exchange_refuses_declined_permission():
    connector = _connector(
        _oauth_handler(
            permissions=[
                {"permission": "pages_show_list", "status": "granted"},
                {"permission": "pages_manage_posts", "status": "declined"},
            ]
        )
    )
    with pytest.raises(ProviderRejected):
        connector.exchange_code(code="c", code_verifier="v", redirect_uri=REDIRECT)


def test_exchange_refuses_user_without_pages():
    connector = _connector(_oauth_handler(pages=[]))
    with pytest.raises(ProviderRejected, match="does not manage any Page"):
        connector.exchange_code(code="c", code_verifier="v", redirect_uri=REDIRECT)


def test_exchange_refuses_multiple_pages_instead_of_guessing():
    pages = [
        {"id": "p1", "name": "One", "access_token": "T1"},
        {"id": "p2", "name": "Two", "access_token": "T2"},
    ]
    connector = _connector(_oauth_handler(pages=pages))
    with pytest.raises(ProviderRejected, match="several Pages"):
        connector.exchange_code(code="c", code_verifier="v", redirect_uri=REDIRECT)


def test_every_token_bearing_call_sends_appsecret_proof():
    seen = []

    def handler(request):
        seen.append(request)
        return _oauth_handler()(request)

    _connector(handler).exchange_code(code="c", code_verifier="v", redirect_uri=REDIRECT)
    accounts = next(r for r in seen if r.url.path.endswith("/me/accounts"))
    assert accounts.url.params["appsecret_proof"] == appsecret_proof("fixture-long", APP_SECRET)
    assert accounts.headers["Authorization"] == "Bearer fixture-long"
    assert "fixture-long" not in str(accounts.url)  # the token travels in the header, not the URL


# --- identity -----------------------------------------------------------------------------------


def test_get_account_returns_the_page_identity_from_meta():
    connector = _connector(lambda r: _json({"id": "page-42", "name": "Test Page", "username": "testpage"}))
    account = connector.get_account("PAGE-TOKEN")
    assert account.provider_account_id == "page-42"
    assert account.display_name == "Test Page" and account.handle == "testpage"


def test_get_account_without_id_is_rejected():
    connector = _connector(lambda r: _json({"name": "No id"}))
    with pytest.raises(ProviderRejected):
        connector.get_account("PAGE-TOKEN")


# --- publishing ---------------------------------------------------------------------------------


def test_publish_returns_meta_post_id_only():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = parse_qs(request.content.decode())
        return _json({"id": "page-42_9988"})

    result = _connector(handler).publish("PAGE-TOKEN", "page-42", PublishRequest(body="Hello", idempotency_key="k"))
    assert seen["path"].endswith("/page-42/feed")
    assert seen["body"]["message"] == ["Hello"]
    assert result.provider_post_id == "page-42_9988"


def test_publish_without_returned_id_is_ambiguous_not_success():
    connector = _connector(lambda r: _json({}))
    with pytest.raises(ProviderAmbiguous):
        connector.publish("PAGE-TOKEN", "page-42", PublishRequest(body="x", idempotency_key="k"))


def test_publish_timeout_after_sending_is_ambiguous_so_it_is_never_blindly_retried():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderAmbiguous):
        _connector(handler).publish("PAGE-TOKEN", "page-42", PublishRequest(body="x", idempotency_key="k"))


def test_read_timeout_is_transient_because_get_has_no_side_effects():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderTransient):
        _connector(handler).get_account("PAGE-TOKEN")


def test_publish_status_reports_published_only_when_meta_confirms():
    connector = _connector(
        lambda r: _json(
            {"id": "page-42_9988", "is_published": True, "permalink_url": "https://www.facebook.com/p/9988"}
        )
    )
    status = connector.get_publish_status("PAGE-TOKEN", "page-42_9988")
    assert status.state == "PUBLISHED" and status.provider_post_url == "https://www.facebook.com/p/9988"


def test_publish_status_not_published_is_processing():
    connector = _connector(lambda r: _json({"id": "x", "is_published": False}))
    assert connector.get_publish_status("PAGE-TOKEN", "x").state == "PROCESSING"


def test_idempotency_lookup_is_unsupported_so_the_worker_parks_for_review():
    connector = _connector(lambda r: _json({}))
    with pytest.raises(UnsupportedCapability):
        connector.find_by_idempotency_key("PAGE-TOKEN", "page-42", "key")


def test_revoke_is_unsupported_and_says_so():
    connector = _connector(lambda r: _json({}))
    with pytest.raises(UnsupportedCapability, match="Remove the app"):
        connector.revoke("PAGE-TOKEN")


# --- error mapping -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "response, expected",
    [
        (_graph_error(190, "token expired", 400), ProviderAuthError),
        (_graph_error(200, "permission", 403), ProviderAuthError),
        (
            _graph_error(
                4,
                "app limit",
                429,
            ),
            ProviderRateLimited,
        ),
        (_graph_error(100, "bad param", 400), ProviderRejected),
        (_json({"error": {"message": "server", "code": 2, "is_transient": True}}, 500), ProviderTransient),
        (httpx.Response(503, text="unavailable"), ProviderTransient),
    ],
)
def test_graph_errors_map_to_the_connector_taxonomy(response, expected):
    connector = _connector(lambda r: response)
    with pytest.raises(expected):
        connector.get_publish_status("PAGE-TOKEN", "x")


def test_rate_limit_keeps_retry_after():
    connector = _connector(
        lambda r: httpx.Response(429, json={"error": {"code": 613, "message": "slow"}}, headers={"retry-after": "120"})
    )
    with pytest.raises(ProviderRateLimited) as info:
        connector.get_publish_status("PAGE-TOKEN", "x")
    assert info.value.retry_after == 120


def test_error_messages_do_not_echo_tokens():
    connector = _connector(lambda r: _graph_error(190, "Session has expired"))
    with pytest.raises(ProviderAuthError) as info:
        connector.get_account("PAGE-SECRET-TOKEN")
    assert "PAGE-SECRET-TOKEN" not in str(info.value)


# --- registration --------------------------------------------------------------------------------


@pytest.fixture()
def clean_registry(monkeypatch):
    with registry.override_connectors():
        yield monkeypatch


def test_not_registered_without_meta_credentials(clean_registry, monkeypatch):
    monkeypatch.setenv("META_APP_ID", "")
    monkeypatch.setenv("META_APP_SECRET", "")
    get_settings.cache_clear()
    try:
        assert register_configured_connectors() == []
        assert registry.registered_platforms() == []
    finally:
        get_settings.cache_clear()


def test_registered_when_configured(clean_registry, monkeypatch):
    monkeypatch.setenv("META_APP_ID", APP_ID)
    monkeypatch.setenv("META_APP_SECRET", APP_SECRET)
    get_settings.cache_clear()
    try:
        assert register_configured_connectors() == ["FACEBOOK"]
        assert registry.registered_platforms() == ["FACEBOOK"]
    finally:
        get_settings.cache_clear()


def test_meta_id_without_secret_fails_startup(monkeypatch):
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError, match="set together"):
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://u:p@h/db",
            jwt_secret="x" * 40,
            encryption_keys="k1:" + "ab" * 32,
            encryption_active_key_id="k1",
            meta_app_id=APP_ID,
            meta_app_secret="",
        )
