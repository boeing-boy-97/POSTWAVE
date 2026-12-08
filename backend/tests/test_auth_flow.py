"""Login flow end to end through the real HTTP app: status codes, JSON error shapes, session restore, protection."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(db):
    return TestClient(create_app())


def _account(client, value: str | None = None):
    value = value or "correct-horse-1"
    email = f"flow-{uuid.uuid4().hex[:8]}@example.com"
    res = client.post("/api/auth/signup", json={"name": "Flow", "email": email, "password": value})
    assert res.status_code == 201, res.text
    return email


def test_unknown_api_path_is_a_json_404_not_html(client):
    res = client.post("/api/auth/does-not-exist", json={})
    assert res.status_code == 404
    assert res.headers["content-type"].startswith("application/json")
    assert res.json()["code"] == "NOT_FOUND"
    assert isinstance(res.json()["error"], str)


def test_wrong_method_is_a_json_405(client):
    res = client.get("/api/auth/signin")
    assert res.status_code == 405
    assert res.json()["code"] == "METHOD_NOT_ALLOWED"


def test_correct_password_returns_token_and_user(client):
    email = _account(client)
    res = client.post("/api/auth/signin", json={"email": email, "password": "correct-horse-1"})
    assert res.status_code == 200
    body = res.json()
    assert body["token"] and body["user"]["email"] == email


def test_wrong_password_is_401_with_a_safe_message(client):
    email = _account(client)
    res = client.post("/api/auth/signin", json={"email": email, "password": "wrong-password-1"})
    assert res.status_code == 401
    assert res.json() == {"error": "Incorrect email or password.", "code": "INVALID_CREDENTIALS", "details": {}}


def test_unknown_account_gets_the_same_401_so_emails_cannot_be_probed(client):
    _account(client)
    wrong_pw = client.post("/api/auth/signin", json={"email": "nobody-here@example.com", "password": "x" * 12})
    existing_wrong = client.post("/api/auth/signin", json={"email": "flow-missing@example.com", "password": "x" * 12})
    assert wrong_pw.status_code == existing_wrong.status_code == 401
    assert wrong_pw.json()["error"] == existing_wrong.json()["error"]
    assert wrong_pw.json()["code"] == existing_wrong.json()["code"] == "INVALID_CREDENTIALS"


@pytest.mark.parametrize(
    "payload",
    [{"email": "not-an-email", "password": "x"}, {"password": "x"}, {"email": "a@b.co"}],
)
def test_invalid_sign_in_data_is_400_with_validation_code(client, payload):
    res = client.post("/api/auth/signin", json=payload)
    assert res.status_code == 400
    assert res.json()["code"] == "VALIDATION_ERROR"


def test_session_is_restored_from_the_stored_token(client):
    email = _account(client)
    token = client.post("/api/auth/signin", json={"email": email, "password": "correct-horse-1"}).json()["token"]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200 and me.json()["user"]["email"] == email
    workspaces = client.get("/api/workspaces", headers={"Authorization": f"Bearer {token}"})
    assert workspaces.status_code == 200 and len(workspaces.json()) >= 1


def test_dashboard_data_requires_a_session(client):
    res = client.get("/api/workspaces")
    assert res.status_code == 401
    assert res.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.parametrize("header", ["Bearer not-a-real-token", "Bearer a.b.c", "Basic abc"])
def test_bad_tokens_are_rejected_without_detail(client, header):
    res = client.get("/api/auth/me", headers={"Authorization": header})
    assert res.status_code == 401
    assert "signature" not in res.text.lower() and "decode" not in res.text.lower()


def test_unexpected_server_errors_do_not_leak_internals(client, monkeypatch):
    from app.services import auth as auth_service

    def boom(*args, **kwargs):
        raise RuntimeError("connection to postgresql://user:SECRETPASSWORD@db.example failed")

    monkeypatch.setattr(auth_service, "authenticate", boom)
    client = TestClient(create_app(), raise_server_exceptions=False)  # production sees the 500, not a re-raise
    res = client.post("/api/auth/signin", json={"email": "a@example.com", "password": "password-1"})
    assert res.status_code == 500
    assert res.json()["code"] == "INTERNAL_ERROR"
    assert "SECRETPASSWORD" not in res.text and "postgresql" not in res.text
