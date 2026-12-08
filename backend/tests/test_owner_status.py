"""Owner-only provider status: derivation rules, access control, and no secret values in responses.

Mock tests. No provider is contacted. Connectors are replaced with the test-only FakeConnector.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.integrations.registry import override_connectors
from app.integrations.status import (
    NOT_CONFIGURED,
    NOT_IMPLEMENTED,
    NOT_REGISTERED,
    UNVERIFIED,
    is_platform_owner,
    parse_review_status,
    provider_statuses,
)
from app.main import create_app
from app.services.accounts import redirect_uri_for
from tests.fakes import FakeConnector

OWNER = "owner@example.com"
SECRET = "SUPER-SECRET-VALUE-do-not-leak"


@pytest.fixture()
def client(db, monkeypatch):
    monkeypatch.setenv("PLATFORM_OWNER_EMAILS", OWNER)
    monkeypatch.setenv("META_APP_ID", "meta-app-id-123")
    monkeypatch.setenv("META_APP_SECRET", SECRET)
    monkeypatch.setenv("INSTAGRAM_APP_ID", "")
    monkeypatch.setenv("INSTAGRAM_APP_SECRET", "")
    monkeypatch.setenv("PROVIDER_REVIEW_STATUS", '{"FACEBOOK": "READY_FOR_TESTING"}')
    get_settings.cache_clear()
    yield TestClient(create_app())
    get_settings.cache_clear()


def _signup(client, email):
    res = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "long-enough-pw", "name": "P", "workspace_name": "WS"},
    )
    assert res.status_code == 201, res.text
    return res.json()["token"]


def _state(body, platform):
    return next(p for p in body["providers"] if p["platform"] == platform)


def test_anonymous_request_is_rejected(client):
    assert client.get("/api/platform-owner/providers").status_code == 401


def test_signed_in_customer_gets_403_without_platform_details(client):
    token = _signup(client, "customer@example.com")
    res = client.get("/api/platform-owner/providers", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 403
    assert res.json()["code"] == "FORBIDDEN"
    assert "FACEBOOK" not in res.text and "callback" not in res.text


def test_owner_sees_every_platform_with_real_state(client):
    token = _signup(client, OWNER)
    with override_connectors(FakeConnector()):  # registers BLUESKY only
        res = client.get("/api/platform-owner/providers", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    body = res.json()
    assert len(body["providers"]) == 10
    facebook = _state(body, "FACEBOOK")
    # Facebook has credentials but no connector registered in this test, so it is NOT_REGISTERED.
    assert facebook["state"] == NOT_REGISTERED
    assert facebook["credentials_configured"] is True
    assert facebook["connectable"] is False
    assert _state(body, "YOUTUBE")["state"] == NOT_IMPLEMENTED
    assert _state(body, "INSTAGRAM")["state"] == NOT_CONFIGURED


def test_secret_values_never_appear_in_the_response(client):
    token = _signup(client, OWNER)
    res = client.get("/api/platform-owner/providers", headers={"Authorization": f"Bearer {token}"})
    assert SECRET not in res.text
    assert "meta-app-id-123" not in res.text


def test_declared_state_and_unmeasured_checks_are_reported(client):
    token = _signup(client, OWNER)
    fake = FakeConnector()
    fake.platform = "FACEBOOK"  # instance override: the test double is registered as Facebook
    with override_connectors(fake):
        body = client.get("/api/platform-owner/providers", headers={"Authorization": f"Bearer {token}"}).json()
    facebook = _state(body, "FACEBOOK")
    assert facebook["state"] == "READY_FOR_TESTING"  # declared by the owner
    assert facebook["connection_test"] is None
    assert facebook["last_verified_at"] is None


def test_owner_list_is_case_insensitive_and_empty_means_nobody(monkeypatch):
    monkeypatch.setenv("PLATFORM_OWNER_EMAILS", " Owner@Example.com , other@example.com ")
    settings = Settings()
    assert is_platform_owner(settings, "owner@example.COM")
    assert not is_platform_owner(settings, "someone@example.com")
    monkeypatch.setenv("PLATFORM_OWNER_EMAILS", "")
    assert not is_platform_owner(Settings(), OWNER)


def test_derivation_rules_without_http():
    settings = Settings(meta_app_id="id", meta_app_secret="s", instagram_app_id="", instagram_app_secret="")
    rows = {p["platform"]: p for p in provider_statuses(settings, {"FACEBOOK"}, redirect_uri_for)}
    assert rows["FACEBOOK"]["state"] == UNVERIFIED  # credentials, connector, no declared state
    assert rows["INSTAGRAM"]["state"] == NOT_CONFIGURED
    # LinkedIn has a connector with its own credential fields now, so without them it is NOT_CONFIGURED.
    assert rows["LINKEDIN"]["state"] == NOT_CONFIGURED
    assert rows["FACEBOOK"]["callback_url"].endswith("/api/oauth/facebook/callback")
    assert rows["LINKEDIN"]["callback_url"].endswith("/api/oauth/linkedin/callback")


def test_declared_state_applies_only_when_credentials_and_connector_exist():
    settings = Settings(
        meta_app_id="id",
        meta_app_secret="s",
        provider_review_status='{"FACEBOOK": "AWAITING_APPROVAL"}',
    )
    rows = {p["platform"]: p for p in provider_statuses(settings, {"FACEBOOK"}, redirect_uri_for)}
    assert rows["FACEBOOK"]["state"] == "AWAITING_APPROVAL"
    assert rows["FACEBOOK"]["declared_review_state"] == "AWAITING_APPROVAL"
    unregistered = {p["platform"]: p for p in provider_statuses(settings, set(), redirect_uri_for)}
    assert unregistered["FACEBOOK"]["state"] == NOT_REGISTERED


def test_review_status_parser_rejects_bad_input():
    assert parse_review_status("") == {}
    assert parse_review_status('{"X": "READY_FOR_TESTING"}') == {"X": "READY_FOR_TESTING"}
    for bad in ["not json", "[]", '{"NOPE": "READY_FOR_TESTING"}', '{"X": "LIVE_FOREVER"}']:
        with pytest.raises(ValueError):
            parse_review_status(bad)


def test_invalid_review_status_stops_startup_configuration():
    with pytest.raises(ValidationError):
        Settings(provider_review_status='{"X": "LIVE_FOREVER"}')
