"""Ported library features: campaigns must go through approval, analytics must not invent metrics,
AI output must be labelled, and uploads must fail explicitly without storage."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.time import utcnow
from app.domain.enums import AccountStatus, PostStatus
from app.main import create_app
from app.models import ContentPost, SocialAccount
from app.models.base import new_id
from app.services import ai, library, media
from app.services.auth import signup


def _owner(db, email="lib@example.com"):
    user, ws = signup(db, email=email, password="long-enough-pw", name="Lib", workspace_name="Lib WS")
    db.commit()
    return user, ws


def _account(db, ws, platform="LINKEDIN", provider_id="acct-li"):
    acc = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform=platform,
        provider_account_id=provider_id,
        display_name=platform,
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=ws.created_by_id,
    )
    db.add(acc)
    db.commit()
    return acc


@pytest.fixture()
def client(db):
    return TestClient(create_app())


def _login(client, email="api-lib@example.com"):
    res = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "long-enough-pw", "name": "Lib", "workspaceName": "Lib WS"},
    )
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


# --- campaigns -----------------------------------------------------------------------------------
def test_campaign_approval_creates_drafts_in_approval_flow_never_scheduled(db):
    user, ws = _owner(db)
    _account(db, ws, "LINKEDIN")
    campaign = library.generate_campaign(db, user.id, name="Spring", objective="Grow", days=3, platforms=["LINKEDIN"])

    created, skipped = library.approve_campaign(db, user.id, campaign.id)

    assert (created, skipped) == (3, 0)
    posts = db.scalars(select(ContentPost).where(ContentPost.workspace_id == ws.id)).all()
    assert len(posts) == 3
    assert all(p.status == PostStatus.PENDING_APPROVAL for p in posts)
    assert all(p.scheduled_at is None for p in posts)
    assert all(p.status != PostStatus.SCHEDULED for p in posts)


def test_campaign_cannot_be_approved_twice(db):
    user, ws = _owner(db, "twice@example.com")
    _account(db, ws, "LINKEDIN")
    campaign = library.generate_campaign(db, user.id, name="C", objective="Goal here", days=2, platforms=["LINKEDIN"])
    library.approve_campaign(db, user.id, campaign.id)

    from app.core.errors import Conflict

    with pytest.raises(Conflict):
        library.approve_campaign(db, user.id, campaign.id)


def test_campaign_without_matching_account_creates_nothing(db):
    user, _ = _owner(db, "noacc@example.com")
    campaign = library.generate_campaign(db, user.id, name="C", objective="Goal here", days=2, platforms=["LINKEDIN"])

    from app.core.errors import Unprocessable

    with pytest.raises(Unprocessable):
        library.approve_campaign(db, user.id, campaign.id)
    assert db.scalars(select(ContentPost)).all() == []


def test_campaign_is_private_to_its_owner(db):
    owner, _ = _owner(db, "own@example.com")
    other, _ = _owner(db, "other@example.com")
    campaign = library.generate_campaign(db, owner.id, name="C", objective="Goal here", days=1, platforms=["X"])

    from app.core.errors import NotFound

    with pytest.raises(NotFound):
        library.delete_campaign(db, other.id, campaign.id)


# --- analytics ----------------------------------------------------------------------------------
def test_analytics_reports_counts_and_no_fabricated_metrics(db):
    user, _ws = _owner(db, "an@example.com")
    summary = library.analytics_summary(db, user.id)
    assert summary["metricsAvailable"] is False
    assert summary["totalImpressions"] is None
    assert summary["totalLikes"] is None
    assert summary["averageEngagementRate"] is None
    assert summary["weeklyTrend"] == []
    assert summary["totalPosts"] == 0


# --- AI -----------------------------------------------------------------------------------------
def test_ai_without_provider_key_is_labelled_template_output(monkeypatch):
    from app.core import config

    monkeypatch.setattr(config.get_settings(), "openai_api_key", "", raising=False)
    result = asyncio.run(
        ai.generate_post(
            topic="remote work", platform="LINKEDIN", tone="x", audience=None, instructions=None, brand_context=[]
        )
    )
    assert result["source"] == "template"
    assert result["fallbackReason"] == "NOT_CONFIGURED"
    assert "qualityScore" not in result
    assert "readabilityGrade" not in result
    assert "brandAlignmentPercent" not in result


def test_adapt_all_has_no_scores():
    result = ai.adapt_all_platforms("We shipped a new planner feature today.")
    assert result["source"] == "template"
    assert "qualityScore" not in result
    assert set(result["variants"]) >= {"INSTAGRAM", "LINKEDIN", "X"}
    assert len(result["variants"]["X"]) <= 273


# --- uploads ------------------------------------------------------------------------------------
def test_upload_fails_explicitly_without_storage(client, monkeypatch):
    from app.core import config

    settings = config.get_settings()
    monkeypatch.setattr(settings, "cloudinary_cloud_name", "", raising=False)
    monkeypatch.setattr(settings, "cloudinary_api_key", "", raising=False)
    monkeypatch.setattr(settings, "cloudinary_api_secret", "", raising=False)
    headers = _login(client, "up@example.com")
    ws_id = client.get("/api/workspaces", headers=headers).json()[0]["id"]

    res = client.post(
        "/api/upload",
        headers=headers,
        data={"workspace_id": ws_id},
        files={"file": ("a.png", b"\x89PNG", "image/png")},
    )
    assert res.status_code == 503
    assert res.json()["code"] == "STORAGE_NOT_CONFIGURED"


def test_upload_rejects_non_media_and_oversize():
    from app.core.errors import AppError

    with pytest.raises(AppError):
        media.validate("application/pdf", 10)
    with pytest.raises(AppError):
        media.validate("image/png", media.MAX_BYTES + 1)
    media.validate("video/mp4", 1024)


def test_cloudinary_signature_matches_documented_algorithm():
    # sha1("timestamp=1315060510" + secret), per Cloudinary's signing docs.
    assert (
        media.sign({"timestamp": 1315060510}, "abcd")
        == __import__("hashlib").sha1(b"timestamp=1315060510abcd").hexdigest()
    )


# --- HTTP surface -------------------------------------------------------------------------------
def test_brand_voice_and_documents_round_trip(client):
    headers = _login(client, "brand-api@example.com")
    res = client.get("/api/brand", headers=headers)
    assert res.status_code == 200
    assert res.json()["success"] is True
    assert res.json()["brandVoice"]

    res = client.put("/api/brand/voice", headers=headers, json={"brandVoice": "Warm and direct"})
    assert res.json()["brandVoice"] == "Warm and direct"

    res = client.post(
        "/api/brand",
        headers=headers,
        json={"title": "Guidelines", "docType": "GUIDELINE", "content": "Always cite the source for claims."},
    )
    assert res.status_code == 201
    doc_id = res.json()["data"]["id"]
    assert client.delete(f"/api/brand/{doc_id}", headers=headers).json()["success"] is True


def test_brand_rejects_unknown_doc_type(client):
    headers = _login(client, "brand-bad@example.com")
    res = client.post(
        "/api/brand", headers=headers, json={"title": "X", "docType": "NOPE", "content": "long enough content"}
    )
    assert res.status_code == 400


def test_library_routes_require_session(client):
    assert client.get("/api/templates").status_code == 401
    assert client.get("/api/campaigns").status_code == 401
    assert client.get("/api/analytics").status_code == 401
    assert client.post("/api/ai/generate", json={"topic": "hello there"}).status_code == 401


def test_campaign_generate_and_approve_over_http(client, db):
    headers = _login(client, "camp-api@example.com")
    res = client.post(
        "/api/campaigns/generate",
        headers=headers,
        json={"name": "Launch", "objective": "Get sign-ups", "durationDays": 2, "targetPlatforms": ["LINKEDIN"]},
    )
    assert res.status_code == 201, res.text
    cid = res.json()["data"]["id"]
    assert res.json()["data"]["source"] == "template"

    # No connected account yet, so approval refuses instead of creating orphan drafts.
    res = client.post(f"/api/campaigns/{cid}/approve-schedule", headers=headers)
    assert res.status_code == 422
    assert res.json()["code"] == "NO_ACCOUNTS"


def test_ai_generate_http_labels_source(client):
    headers = _login(client, "ai-api@example.com")
    res = client.post(
        "/api/ai/generate", headers=headers, json={"topic": "customer onboarding", "platform": "LINKEDIN"}
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["source"] in ("template", "ai")
    assert "qualityScore" not in data
