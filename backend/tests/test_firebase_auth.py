"""Firebase sign-in: token verification rules and the exchange into an app session."""

from __future__ import annotations

import datetime as dt
import uuid
from types import SimpleNamespace

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import User
from app.security import firebase as firebase_security

PROJECT = "postwave-test-project"
KID = "test-kid-1"
ISSUER = f"https://securetoken.google.com/{PROJECT}"


def _keypair() -> tuple[rsa.RSAPrivateKey, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "securetoken.system.gserviceaccount.com")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return key, cert.public_bytes(serialization.Encoding.PEM).decode()


KEY, CERT_PEM = _keypair()
OTHER_KEY, _ = _keypair()
PRIVATE_PEM = KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()
OTHER_PRIVATE_PEM = OTHER_KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()


@pytest.fixture(autouse=True)
def firebase_env(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = SimpleNamespace(firebase_project_id=PROJECT)
    monkeypatch.setattr(firebase_security, "get_settings", lambda: stub)
    monkeypatch.setattr(firebase_security, "_fetch_certificates", lambda: {KID: CERT_PEM})
    monkeypatch.setitem(firebase_security._cache, "certs", {})
    monkeypatch.setitem(firebase_security._cache, "fetched_at", 0.0)


@pytest.fixture()
def client(db):
    return TestClient(create_app())


def _claims(**overrides) -> dict:
    now = int(dt.datetime.now(dt.UTC).timestamp())
    claims = {
        "iss": ISSUER,
        "aud": PROJECT,
        "iat": now,
        "exp": now + 3600,
        "auth_time": now,
        "sub": f"uid-{uuid.uuid4().hex[:12]}",
        "email": f"fb-{uuid.uuid4().hex[:8]}@example.com",
        "email_verified": True,
        "name": "Firebase User",
        "firebase": {"sign_in_provider": "password"},
    }
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


def _token(claims: dict | None = None, *, private_pem: str = PRIVATE_PEM, kid: str = KID) -> str:
    return jwt.encode(claims or _claims(), private_pem, algorithm="RS256", headers={"kid": kid})


def _exchange(client: TestClient, token: str):
    return client.post("/api/auth/firebase", json={"idToken": token})


def test_valid_token_creates_account_and_returns_app_session(client, db):
    claims = _claims()
    res = _exchange(client, _token(claims))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["user"]["email"] == claims["email"]
    assert body["user"]["name"] == "Firebase User"
    assert body["workspace"]["role"] == "owner"
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200
    assert me.json()["user"]["email"] == claims["email"]


def test_second_sign_in_reuses_the_same_account(client, db):
    claims = _claims()
    first = _exchange(client, _token(claims)).json()
    second = _exchange(client, _token(claims))
    assert second.status_code == 200
    assert second.json()["user"]["id"] == first["user"]["id"]
    assert second.json()["workspace"] is None


def test_existing_password_account_with_verified_email_is_linked(client, db):
    email = f"linked-{uuid.uuid4().hex[:8]}@example.com"
    signup = client.post("/api/auth/signup", json={"name": "Old", "email": email, "password": "correct-horse-1"})
    assert signup.status_code == 201
    res = _exchange(client, _token(_claims(email=email, email_verified=True)))
    assert res.status_code == 200
    assert res.json()["user"]["id"] == signup.json()["user"]["id"]


def test_unverified_email_is_refused_and_creates_nothing(client, db):
    email = f"unverified-{uuid.uuid4().hex[:8]}@example.com"
    res = _exchange(client, _token(_claims(email=email, email_verified=False)))
    assert res.status_code == 403
    assert res.json()["code"] == "EMAIL_NOT_VERIFIED"
    assert db.scalar(select(User).where(User.email == email)) is None


def test_missing_email_verified_claim_is_refused(client, db):
    claims = _claims()
    claims.pop("email_verified", None)
    res = _exchange(client, _token(claims))
    assert res.status_code == 403
    assert res.json()["code"] == "EMAIL_NOT_VERIFIED"


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "some-other-project"},
        {"iss": "https://securetoken.google.com/some-other-project"},
        {"exp": int(dt.datetime.now(dt.UTC).timestamp()) - 60},
        {"sub": ""},
        {"auth_time": None},
    ],
    ids=["wrong-audience", "wrong-issuer", "expired", "empty-subject", "missing-auth-time"],
)
def test_invalid_claims_are_rejected(client, claims):
    res = _exchange(client, _token(_claims(**claims)))
    assert res.status_code == 401
    assert res.json()["code"] == "FIREBASE_TOKEN_INVALID"


def test_token_signed_by_an_unknown_key_is_rejected(client):
    res = _exchange(client, _token(private_pem=OTHER_PRIVATE_PEM))
    assert res.status_code == 401
    assert res.json()["code"] == "FIREBASE_TOKEN_INVALID"


def test_unknown_key_id_is_rejected(client):
    res = _exchange(client, _token(kid="not-a-google-key"))
    assert res.status_code == 401
    assert res.json()["code"] == "FIREBASE_TOKEN_INVALID"


def test_hs256_token_cannot_masquerade_as_firebase(client):
    forged = jwt.encode(
        _claims(), "test-secret-test-secret-test-secret-0123456789", algorithm="HS256", headers={"kid": KID}
    )
    res = _exchange(client, forged)
    assert res.status_code == 401
    assert res.json()["code"] == "FIREBASE_TOKEN_INVALID"


def test_unsigned_token_is_rejected(client):
    unsigned = jwt.encode(_claims(), key="", algorithm="none")
    res = _exchange(client, unsigned)
    assert res.status_code == 401


def test_not_configured_server_refuses_clearly(client, monkeypatch):
    monkeypatch.setattr(firebase_security, "get_settings", lambda: SimpleNamespace(firebase_project_id=""))
    res = _exchange(client, _token())
    assert res.status_code >= 400
    assert res.json()["code"] == "FIREBASE_NOT_CONFIGURED"


def test_certificate_outage_returns_a_gateway_error_not_a_crash(client, monkeypatch):
    def down() -> dict[str, str]:
        raise firebase_security.BadGateway("down", code="FIREBASE_UNAVAILABLE")

    monkeypatch.setattr(firebase_security, "_fetch_certificates", down)
    res = _exchange(client, _token())
    assert res.status_code == 502
    assert res.json()["code"] == "FIREBASE_UNAVAILABLE"


def test_malformed_body_is_a_validation_error(client):
    res = client.post("/api/auth/firebase", json={"idToken": "short"})
    assert res.status_code == 400
    assert res.json()["code"] == "VALIDATION_ERROR"


def test_providers_advertise_firebase_without_secrets(client):
    res = client.get("/api/auth/providers")
    assert res.status_code == 200
    body = res.json()
    assert body["firebase"] is True
    assert all(isinstance(v, bool) for v in body.values())
