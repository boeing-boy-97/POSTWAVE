"""HTTP layer: authentication, CORS, error envelope, OAuth callback redirects."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.integrations.registry import override_connectors
from app.main import create_app
from tests.fakes import FakeConnector


@pytest.fixture()
def client(db):
    return TestClient(create_app())


def _signup(client, email="api@example.com"):
    res = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "long-enough-pw", "name": "Api", "workspace_name": "Api WS"},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_health_reports_database_reachable(client):
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_protected_routes_require_a_session(client):
    res = client.get("/api/auth/me")
    assert res.status_code == 401
    assert res.json()["code"] == "AUTH_REQUIRED"


def test_forged_session_token_is_rejected(client):
    res = client.get("/api/auth/me", headers=_auth("not.a.jwt"))
    assert res.status_code == 401
    assert res.json()["code"] == "TOKEN_INVALID"


def test_signup_then_me(client):
    body = _signup(client)
    assert body["user"]["email"] == "api@example.com"
    assert "password" not in str(body)
    me = client.get("/api/auth/me", headers=_auth(body["token"]))
    assert me.status_code == 200
    assert me.json()["user"]["email"] == "api@example.com"


def test_signin_wrong_password_is_generic(client):
    _signup(client)
    bad = client.post("/api/auth/signin", json={"email": "api@example.com", "password": "wrong-password"})
    missing = client.post("/api/auth/signin", json={"email": "nobody@example.com", "password": "wrong-password"})
    assert bad.status_code == missing.status_code == 401
    assert bad.json()["error"] == missing.json()["error"]


def test_signup_without_workspace_name_gets_default(client):
    body = client.post(
        "/api/auth/signup",
        json={"email": "defaults@example.com", "password": "long-enough-pw", "name": "Dana"},
    )
    assert body.status_code == 201, body.text
    assert body.json()["workspace"]["name"] == "Dana's workspace"


def test_validation_error_is_a_plain_message_for_the_web_client(client):
    res = client.post("/api/auth/signup", json={"email": "not-an-email", "password": "x", "name": "n"})
    assert res.status_code == 422
    body = res.json()
    assert isinstance(body["error"], str) and body["error"]
    assert body["code"] == "VALIDATION_ERROR"


def test_password_reset_fails_explicitly_instead_of_faking_success(client):
    for path in ("/api/auth/forgot-password", "/api/auth/reset-password"):
        res = client.post(path, json={"email": "x@example.com", "token": "t", "newPassword": "long-enough-pw"})
        assert res.status_code == 501
        assert res.json()["code"] == "PASSWORD_RESET_UNAVAILABLE"
        assert "resetToken" not in res.text


def test_duplicate_signup_is_conflict(client):
    _signup(client)
    res = client.post(
        "/api/auth/signup",
        json={"email": "api@example.com", "password": "long-enough-pw", "name": "x", "workspace_name": "y"},
    )
    assert res.status_code == 409
    assert res.json()["code"] == "ACCOUNT_EXISTS"


def test_cors_allows_only_the_configured_frontend(client):
    allowed = client.options(
        "/api/auth/me",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"
    denied = client.options(
        "/api/auth/me",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in denied.headers
    assert denied.headers.get("access-control-allow-origin") != "*"


def test_workspace_routes_hide_other_tenants(client):
    alice = _signup(client, "alice-api@example.com")
    bob = _signup(client, "bob-api@example.com")
    alice_ws = client.get("/api/workspaces", headers=_auth(alice["token"])).json()[0]["id"]
    res = client.get(f"/api/workspaces/{alice_ws}/posts", headers=_auth(bob["token"]))
    assert res.status_code == 404
    assert res.json()["code"] == "NOT_FOUND"


def test_post_create_and_read_round_trip(client):

    from app.database.session import session_factory, set_rls_system
    from app.models import Workspace
    from app.services.workspaces import membership_for  # noqa: F401
    from tests.test_publishing import make_account

    user = _signup(client, "poster@example.com")
    ws_id = client.get("/api/workspaces", headers=_auth(user["token"])).json()[0]["id"]
    db = session_factory()()
    set_rls_system(db)  # test setup acts as the trusted system, like the worker
    try:
        account = make_account(db, db.get(Workspace, ws_id))
        account_id = account.id
    finally:
        db.close()
    created = client.post(
        f"/api/workspaces/{ws_id}/posts",
        headers=_auth(user["token"]),
        json={"body": "Hello from the API", "account_ids": [account_id], "timezone": "Asia/Kolkata"},
    )
    assert created.status_code == 201, created.text
    data = created.json()
    assert data["status"] == "DRAFT"
    assert data["body"] == "Hello from the API"
    assert data["timezone"] == "Asia/Kolkata"


def test_invalid_timezone_rejected_by_schema(client):
    user = _signup(client, "tz@example.com")
    ws_id = client.get("/api/workspaces", headers=_auth(user["token"])).json()[0]["id"]
    res = client.post(
        f"/api/workspaces/{ws_id}/posts",
        headers=_auth(user["token"]),
        json={"body": "x", "account_ids": ["a"], "timezone": "Not/AZone"},
    )
    assert res.status_code == 422


def test_publish_now_route_refuses_draft(client):
    user = _signup(client, "pubnow@example.com")
    ws_id = client.get("/api/workspaces", headers=_auth(user["token"])).json()[0]["id"]
    from app.database.session import session_factory, set_rls_system
    from app.models import Workspace
    from tests.test_publishing import make_account

    db = session_factory()()
    set_rls_system(db)  # test setup acts as the trusted system, like the worker
    try:
        account_id = make_account(db, db.get(Workspace, ws_id)).id
    finally:
        db.close()
    post = client.post(
        f"/api/workspaces/{ws_id}/posts",
        headers=_auth(user["token"]),
        json={"body": "draft", "account_ids": [account_id]},
    ).json()
    res = client.post(f"/api/workspaces/{ws_id}/posts/{post['id']}/publish-now", headers=_auth(user["token"]))
    assert res.status_code == 409
    assert res.json()["code"] == "NOT_PUBLISHABLE"


def test_platforms_endpoint_lists_only_registered_connectors(client):
    user = _signup(client, "plat@example.com")
    body = client.get("/api/platforms", headers=_auth(user["token"])).json()
    assert "INSTAGRAM" in body["all"]
    assert body["connectable"] == []
    with override_connectors(FakeConnector()):
        assert client.get("/api/platforms", headers=_auth(user["token"])).json()["connectable"] == ["BLUESKY"]


def test_connect_without_connector_returns_explicit_unavailable(client):
    user = _signup(client, "conn@example.com")
    ws_id = client.get("/api/workspaces", headers=_auth(user["token"])).json()[0]["id"]
    res = client.post(f"/api/workspaces/{ws_id}/accounts/INSTAGRAM/connect", headers=_auth(user["token"]))
    assert res.status_code == 501  # not implemented yet, not a server fault
    assert res.json()["code"] == "PLATFORM_NOT_AVAILABLE"


# --- OAuth callback --------------------------------------------------------------------------
def test_callback_denied_by_user_redirects_without_storing(client):
    res = client.get("/api/oauth/bluesky/callback?error=access_denied", follow_redirects=False)
    assert res.status_code == 302
    query = parse_qs(urlparse(res.headers["location"]).query)
    assert query["status"] == ["denied"]
    assert query["platform"] == ["BLUESKY"]


def test_callback_with_bad_state_redirects_with_error_code(client):
    res = client.get("/api/oauth/bluesky/callback?code=abc&state=forged", follow_redirects=False)
    assert res.status_code == 302
    query = parse_qs(urlparse(res.headers["location"]).query)
    assert query["status"] == ["error"]
    assert query["reason"] == ["OAUTH_STATE_INVALID"]
    assert "code" not in query and "access_token" not in str(query)


def test_callback_missing_parameters(client):
    res = client.get("/api/oauth/bluesky/callback", follow_redirects=False)
    assert parse_qs(urlparse(res.headers["location"]).query)["reason"] == ["MISSING_PARAMETERS"]


def test_full_oauth_round_trip_through_http(client):
    user = _signup(client, "oauth-http@example.com")
    ws_id = client.get("/api/workspaces", headers=_auth(user["token"])).json()[0]["id"]
    fake = FakeConnector()
    with override_connectors(fake):
        started = client.post(f"/api/workspaces/{ws_id}/accounts/BLUESKY/connect", headers=_auth(user["token"]))
        assert started.status_code == 200
        url = started.json()["authorization_url"]
        state = parse_qs(urlparse(url).query)["state"][0]
        res = client.get(f"/api/oauth/bluesky/callback?code=good&state={state}", follow_redirects=False)
        assert parse_qs(urlparse(res.headers["location"]).query)["status"] == ["connected"]
        accounts = client.get(f"/api/workspaces/{ws_id}/accounts", headers=_auth(user["token"])).json()
    assert len(accounts) == 1
    assert accounts[0]["status"] == "CONNECTED"
    assert "access_token" not in accounts[0] and "refresh" not in str(accounts[0]).lower()
    replay = client.get(f"/api/oauth/bluesky/callback?code=good&state={state}", follow_redirects=False)
    assert parse_qs(urlparse(replay.headers["location"]).query)["reason"] == ["OAUTH_STATE_INVALID"]


def test_docs_hidden_in_production(monkeypatch):
    from app.core import config as cfg

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("FRONTEND_URL", "https://app.example.com")
    monkeypatch.setenv("PUBLIC_API_URL", "https://api.example.com")
    monkeypatch.setenv("ENCRYPTION_KEYS", "k1:" + "9f" * 16 + "a3" * 16)
    monkeypatch.setenv("JWT_SECRET", "q8Zr2Lw0vN5tXc7Gh1Bm4Kp9Ys3Df6Ju-prod-test")
    cfg.get_settings.cache_clear()
    try:
        prod = create_app()
        assert prod.docs_url is None and prod.openapi_url is None
    finally:
        monkeypatch.setenv("APP_ENV", "test")
        monkeypatch.delenv("FRONTEND_URL", raising=False)
        monkeypatch.delenv("PUBLIC_API_URL", raising=False)
        monkeypatch.setenv("ENCRYPTION_KEYS", "k1:" + "01" * 32 + ",k0:" + "02" * 32)
        monkeypatch.setenv("JWT_SECRET", "test-secret-test-secret-test-secret-0123456789")
        cfg.get_settings.cache_clear()
