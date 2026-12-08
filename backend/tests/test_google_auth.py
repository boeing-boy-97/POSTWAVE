"""Google sign-in. Google is mocked; no network. Checks state, PKCE, nonce, identity claims, and account rules."""

from __future__ import annotations

import base64
import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.time import utcnow
from app.main import create_app
from app.models import User, Workspace
from app.security.passwords import verify_password
from app.security.tokens import decode_access_token
from app.services import google_auth

CLIENT_ID = "test-client.apps.googleusercontent.com"
CLIENT_SECRET = "google-test-secret-not-real"


@pytest.fixture()
def google_on(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", CLIENT_SECRET)
    get_settings.cache_clear()
    yield
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    get_settings.cache_clear()


def _start(now=None):
    url = google_auth.start_url(now=now)
    q = parse_qs(urlparse(url).query)
    return q["state"][0], q["nonce"][0], q["code_challenge"][0]


def _id_token(nonce: str, **overrides) -> str:
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "google-subject-1",
        "email": "person@example.com",
        "email_verified": True,
        "name": "Person Example",
        "nonce": nonce,
        "exp": int((utcnow() + timedelta(minutes=5)).timestamp()),
    }
    claims.update(overrides)
    return jwt.encode(claims, "unused-because-google-tokens-are-trusted-over-tls", algorithm="HS256")


def _transport(*, id_token: str | None = None, status: int = 200, capture: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture["form"] = dict(parse_qs(request.content.decode()))
        if status != 200:
            return httpx.Response(status, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"id_token": id_token, "access_token": "unused"})

    return httpx.MockTransport(handler)


# --- configuration and start -------------------------------------------------------------------


def test_providers_hide_google_when_not_configured(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    get_settings.cache_clear()
    try:
        assert TestClient(create_app()).get("/api/auth/providers").json() == {
            "password": True,
            "google": False,
            "firebase": False,
        }
    finally:
        get_settings.cache_clear()


def test_providers_expose_only_booleans_never_secrets(google_on):
    body = TestClient(create_app()).get("/api/auth/providers").json()
    assert body == {"password": True, "google": True, "firebase": False}
    assert CLIENT_SECRET not in str(body)


def test_start_redirects_with_pkce_state_and_nonce(google_on):
    response = TestClient(create_app()).get("/api/auth/google/start", follow_redirects=False)
    assert response.status_code == 302
    target = urlparse(response.headers["location"])
    assert target.netloc == "accounts.google.com"
    q = parse_qs(target.query)
    assert q["client_id"] == [CLIENT_ID] and q["response_type"] == ["code"]
    assert q["code_challenge_method"] == ["S256"]
    assert q["redirect_uri"][0].endswith("/api/auth/google/callback")
    assert CLIENT_SECRET not in response.headers["location"]


def test_start_when_not_configured_returns_to_sign_in_with_code(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    get_settings.cache_clear()
    try:
        r = TestClient(create_app()).get("/api/auth/google/start", follow_redirects=False)
        assert "auth_error=GOOGLE_NOT_CONFIGURED" in r.headers["location"]
    finally:
        get_settings.cache_clear()


# --- successful sign-in ------------------------------------------------------------------------


def test_new_google_user_gets_an_account_workspace_and_an_unusable_password(db, google_on):
    state, nonce, _ = _start()
    user, token = google_auth.finish_sign_in(
        db, code="auth-code", state=state, transport=_transport(id_token=_id_token(nonce))
    )
    assert user.email == "person@example.com"
    assert decode_access_token(token) == user.id  # same session token shape as password sign-in
    assert db.scalar(select(Workspace).where(Workspace.created_by_id == user.id)) is not None
    assert verify_password("anything-at-all", user.password_hash) is False


def test_existing_email_signs_into_the_same_account(db, google_on):
    from app.services.auth import signup

    existing, _ = signup(
        db, email="person@example.com", password="correct-horse-1", name="Pat", workspace_name="Pat WS"
    )
    db.commit()
    state, nonce, _ = _start()
    user, _ = google_auth.finish_sign_in(db, code="c", state=state, transport=_transport(id_token=_id_token(nonce)))
    assert user.id == existing.id
    assert len(db.scalars(select(User).where(User.email == "person@example.com")).all()) == 1


def test_pkce_verifier_sent_to_google_matches_the_challenge(db, google_on):
    state, nonce, challenge = _start()
    capture: dict = {}
    google_auth.finish_sign_in(
        db, code="c", state=state, transport=_transport(id_token=_id_token(nonce), capture=capture)
    )
    verifier = capture["form"]["code_verifier"][0]
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert expected == challenge
    assert capture["form"]["client_secret"][0] == CLIENT_SECRET  # sent server-to-server only


# --- refusals ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides, code",
    [
        ({"nonce": "someone-elses"}, "OAUTH_STATE_INVALID"),
        ({"email_verified": False}, "GOOGLE_EMAIL_UNVERIFIED"),
        ({"iss": "https://evil.example.com"}, "GOOGLE_EXCHANGE_FAILED"),
        ({"aud": "another-app.apps.googleusercontent.com"}, "GOOGLE_EXCHANGE_FAILED"),
        ({"exp": int((utcnow() - timedelta(minutes=5)).timestamp())}, "GOOGLE_EXCHANGE_FAILED"),
    ],
)
def test_identity_claims_are_enforced(db, google_on, overrides, code):
    state, nonce, _ = _start()
    token = _id_token(overrides.pop("nonce", nonce), **overrides)
    with pytest.raises(AppError) as info:
        google_auth.finish_sign_in(db, code="c", state=state, transport=_transport(id_token=token))
    assert info.value.code == code


def test_forged_state_is_refused_before_contacting_google(db, google_on):
    forged = jwt.encode(
        {"typ": google_auth.STATE_TYPE, "v": "x", "n": "y", "exp": utcnow() + timedelta(minutes=5)},
        "not-the-server-secret-at-all-0123456789",
        algorithm="HS256",
    )
    capture: dict = {}
    with pytest.raises(AppError) as info:
        google_auth.finish_sign_in(db, code="c", state=forged, transport=_transport(capture=capture))
    assert info.value.code == "OAUTH_STATE_INVALID"
    assert capture == {}  # no request was sent to Google


def test_expired_state_is_refused(db, google_on):
    settings = get_settings()
    expired = jwt.encode(
        {"typ": google_auth.STATE_TYPE, "v": "x", "n": "y", "exp": utcnow() - timedelta(minutes=1)},
        settings.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(AppError) as info:
        google_auth.finish_sign_in(db, code="c", state=expired, transport=_transport())
    assert info.value.code == "OAUTH_STATE_INVALID"


def test_a_state_from_another_flow_type_is_refused(db, google_on):
    other = jwt.encode(
        {"typ": "oauth_connect", "v": "x", "n": "y", "exp": utcnow() + timedelta(minutes=5)},
        get_settings().jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(AppError) as info:
        google_auth.finish_sign_in(db, code="c", state=other, transport=_transport())
    assert info.value.code == "OAUTH_STATE_INVALID"


def test_google_rejecting_the_code_is_reported_without_detail(db, google_on):
    state, _, _ = _start()
    with pytest.raises(AppError) as info:
        google_auth.finish_sign_in(db, code="used-code", state=state, transport=_transport(status=400))
    assert info.value.code == "GOOGLE_EXCHANGE_FAILED"
    assert "invalid_grant" not in info.value.message


# --- callback route ----------------------------------------------------------------------------


def test_callback_puts_the_token_in_the_fragment_not_the_query(db, google_on, monkeypatch):
    user_stub = User(id="u-1", email="x@example.com", password_hash="x", name="X")

    def fake_finish(db_, *, code, state, transport=None):
        assert code == "good-code"
        return user_stub, "session-token-123"

    monkeypatch.setattr(google_auth, "finish_sign_in", fake_finish)
    r = TestClient(create_app()).get("/api/auth/google/callback?code=good-code&state=s", follow_redirects=False)
    location = r.headers["location"]
    assert "?" not in location.split("#")[0]
    assert location.endswith("/auth/callback#token=session-token-123")


def test_callback_denied_or_failed_returns_a_code_only(db, google_on, monkeypatch):
    client = TestClient(create_app())
    denied = client.get("/api/auth/google/callback?error=access_denied", follow_redirects=False)
    assert "auth_error=GOOGLE_DENIED" in denied.headers["location"]

    def boom(*a, **k):
        raise AppError("internal detail that must not leak", code="GOOGLE_EXCHANGE_FAILED")

    monkeypatch.setattr(google_auth, "finish_sign_in", boom)
    failed = client.get("/api/auth/google/callback?code=c&state=s", follow_redirects=False)
    assert "auth_error=GOOGLE_EXCHANGE_FAILED" in failed.headers["location"]
    assert "internal detail" not in failed.headers["location"]
