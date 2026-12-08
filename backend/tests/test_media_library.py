"""Media library: uploads are recorded per user, listing and deletion are owner-only, and post media must
come from the caller's own library or the stock presets.

Mock tests. Cloudinary is replaced by a fake upload function. No network call is made.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.errors import AppError, Conflict, Forbidden, NotFound
from app.core.time import utcnow
from app.database.session import session_factory, set_rls_user
from app.domain.enums import PostStatus, Role
from app.main import create_app
from app.models import ContentPost, MediaAsset, WorkspaceMember
from app.models.base import new_id
from app.services import content, media, media_library
from app.services.auth import signup
from tests.fakes import owned_media

PNG_URL = "https://res.cloudinary.com/demo/image/upload/v1/test/photo.jpg"


def _fake_stored(**overrides):
    """What the mock Cloudinary upload returns."""
    data = {
        "url": PNG_URL,
        "publicId": "test/photo",
        "size": 2048,
        "format": "jpg",
        "resourceType": "image",
        "width": 800,
        "height": 600,
        "duration": None,
    }
    data.update(overrides)
    return data


@pytest.fixture()
def client(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "cloudinary_cloud_name", "demo", raising=False)
    return TestClient(create_app())


def _login(client, email):
    res = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "long-enough-pw", "name": "U", "workspace_name": "WS"},
    )
    assert res.status_code == 201, res.text
    token = res.json()["token"]
    ws_id = client.get("/api/workspaces", headers={"Authorization": f"Bearer {token}"}).json()[0]["id"]
    return {"Authorization": f"Bearer {token}"}, ws_id


# --- upload -------------------------------------------------------------------------------------
def test_upload_is_recorded_as_the_callers_asset_and_returns_its_id(client, monkeypatch, db):
    async def fake_upload(data, content_type, filename):
        return _fake_stored()

    monkeypatch.setattr(media, "upload", fake_upload)
    headers, ws_id = _login(client, "up1@example.com")
    res = client.post(
        "/api/upload",
        headers=headers,
        data={"workspace_id": ws_id},
        files={"file": ("photo.jpg", b"\xff\xd8\xff", "image/jpeg")},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["url"] == PNG_URL and body["assetId"]
    assert body["thumbnailUrl"].startswith("https://res.cloudinary.com/demo/image/upload/c_fill,w_320,h_320")
    row = db.get(MediaAsset, body["assetId"])
    assert row.workspace_id == ws_id and row.owner_user_id is not None and row.deleted_at is None


def test_upload_needs_a_workspace(client, monkeypatch):
    async def fake_upload(data, content_type, filename):  # pragma: no cover - must not be reached
        raise AssertionError("storage must not be used without a workspace")

    monkeypatch.setattr(media, "upload", fake_upload)
    headers, _ = _login(client, "up2@example.com")
    res = client.post("/api/upload", headers=headers, files={"file": ("a.jpg", b"x", "image/jpeg")})
    assert res.status_code == 400 and res.json()["code"] == "WORKSPACE_REQUIRED"


def test_bare_external_url_is_refused(client):
    headers, _ws_id = _login(client, "up3@example.com")
    res = client.post("/api/upload", headers=headers, data={"url": "https://evil.example.net/x.jpg"})
    assert res.status_code == 400 and res.json()["code"] == "EXTERNAL_MEDIA_NOT_SUPPORTED"


def test_unsupported_type_and_oversize_are_refused_before_storage(client, monkeypatch):
    async def fake_upload(data, content_type, filename):  # pragma: no cover - must not be reached
        raise AssertionError("validation must run before storage")

    monkeypatch.setattr(media, "upload", fake_upload)
    headers, ws_id = _login(client, "up4@example.com")
    bad = client.post(
        "/api/upload",
        headers=headers,
        data={"workspace_id": ws_id},
        files={"file": ("a.pdf", b"%PDF", "application/pdf")},
    )
    assert bad.status_code == 400 and bad.json()["code"] == "UNSUPPORTED_MEDIA_TYPE"
    big = client.post(
        "/api/upload",
        headers=headers,
        data={"workspace_id": ws_id},
        files={"file": ("a.jpg", b"0" * (media.MAX_BYTES + 1), "image/jpeg")},
    )
    assert big.status_code == 400 and big.json()["code"] == "FILE_TOO_LARGE"


def test_storage_failure_is_reported_and_no_asset_is_recorded(client, monkeypatch, db):
    async def failing(data, content_type, filename):
        raise media.StorageNotConfigured("Media storage is not configured.")

    monkeypatch.setattr(media, "upload", failing)
    headers, ws_id = _login(client, "up5@example.com")
    res = client.post(
        "/api/upload", headers=headers, data={"workspace_id": ws_id}, files={"file": ("a.jpg", b"x", "image/jpeg")}
    )
    assert res.status_code == 503 and res.json()["code"] == "STORAGE_NOT_CONFIGURED"
    assert db.query(MediaAsset).count() == 0


def test_viewer_cannot_upload(client, monkeypatch, db):
    async def fake_upload(data, content_type, filename):  # pragma: no cover - must not be reached
        raise AssertionError("viewer uploads must be refused before storage")

    monkeypatch.setattr(media, "upload", fake_upload)
    _owner, ws = signup(db, email="v-owner@example.com", password="long-enough-pw", name="O", workspace_name="V")
    viewer, _ = signup(db, email="v-viewer@example.com", password="long-enough-pw", name="V", workspace_name="Vx")
    db.add(WorkspaceMember(id=new_id(), workspace_id=ws.id, user_id=viewer.id, role=Role.VIEWER))
    db.commit()
    with pytest.raises(Forbidden):
        media_library.record_upload(
            db,
            user_id=viewer.id,
            workspace_id=ws.id,
            content_type="image/jpeg",
            stored=_fake_stored(),
        )


# --- list and delete ----------------------------------------------------------------------------
def _two_users_in_one_workspace(db):
    alice, ws = signup(db, email="alice@example.com", password="long-enough-pw", name="A", workspace_name="Team")
    bob, _ = signup(db, email="bob@example.com", password="long-enough-pw", name="B", workspace_name="Bx")
    db.add(WorkspaceMember(id=new_id(), workspace_id=ws.id, user_id=bob.id, role=Role.EDITOR))
    db.commit()
    return alice, bob, ws


def test_listing_shows_only_the_callers_own_files(db):
    alice, bob, ws = _two_users_in_one_workspace(db)
    owned_media(db, user_id=alice.id, workspace_id=ws.id, url="https://cdn.example.com/alice.jpg")
    owned_media(db, user_id=bob.id, workspace_id=ws.id, url="https://cdn.example.com/bob.jpg")
    alice_list = media_library.list_assets(db, user_id=alice.id, workspace_id=ws.id)
    assert [a.url for a in alice_list] == ["https://cdn.example.com/alice.jpg"]
    bob_list = media_library.list_assets(db, user_id=bob.id, workspace_id=ws.id)
    assert [a.url for a in bob_list] == ["https://cdn.example.com/bob.jpg"]


def test_a_non_member_cannot_list_a_workspace(db):
    _alice, _bob, ws = _two_users_in_one_workspace(db)
    outsider, _ = signup(db, email="outsider@example.com", password="long-enough-pw", name="X", workspace_name="Xx")
    # Same answer as every other workspace route: the caller is not a member, so the workspace is not found.
    with pytest.raises(NotFound):
        media_library.list_assets(db, user_id=outsider.id, workspace_id=ws.id)


def test_delete_is_owner_only_and_soft(db):
    alice, bob, ws = _two_users_in_one_workspace(db)
    asset_id = owned_media(db, user_id=alice.id, workspace_id=ws.id, url="https://cdn.example.com/del.jpg")
    with pytest.raises(NotFound):
        media_library.delete_asset(db, user_id=bob.id, workspace_id=ws.id, asset_id=asset_id)
    media_library.delete_asset(db, user_id=alice.id, workspace_id=ws.id, asset_id=asset_id)
    assert media_library.list_assets(db, user_id=alice.id, workspace_id=ws.id) == []
    assert db.get(MediaAsset, asset_id).deleted_at is not None  # soft delete: row kept
    with pytest.raises(NotFound):
        media_library.delete_asset(db, user_id=alice.id, workspace_id=ws.id, asset_id=asset_id)


def test_delete_is_refused_while_a_scheduled_post_uses_the_file(db):
    alice, _bob, ws = _two_users_in_one_workspace(db)
    url = "https://cdn.example.com/busy.jpg"
    asset_id = owned_media(db, user_id=alice.id, workspace_id=ws.id, url=url)
    post = (
        content.create_post(
            db, user_id=alice.id, workspace_id=ws.id, body="hi", account_ids=[], timezone="UTC", media_url=url
        )
        if False
        else None
    )  # placeholder removed below
    # Build a post directly in a scheduled state, the way the scheduler would leave it.
    post = ContentPost(id=new_id(), workspace_id=ws.id, status=PostStatus.SCHEDULED, created_by_id=alice.id)
    db.add(post)
    db.flush()
    from app.models import ContentVersion

    db.add(
        ContentVersion(
            id=new_id(),
            post_id=post.id,
            version_number=1,
            body="hi",
            target_account_ids="[]",
            content_hash="h",
            media_url=url,
            media_type="IMAGE",
            created_by_id=alice.id,
            created_at=utcnow(),
        )
    )
    post.latest_version_number = 1
    db.commit()
    with pytest.raises(Conflict) as raised:
        media_library.delete_asset(db, user_id=alice.id, workspace_id=ws.id, asset_id=asset_id)
    assert raised.value.code == "MEDIA_IN_USE"


# --- post media gate ----------------------------------------------------------------------------
def test_post_may_use_the_callers_own_library_file(db):
    alice, _bob, ws = _two_users_in_one_workspace(db)
    url = "https://cdn.example.com/mine.jpg"
    owned_media(db, user_id=alice.id, workspace_id=ws.id, url=url)
    media_library.require_allowed_media(db, user_id=alice.id, workspace_id=ws.id, media_url=url)  # no raise


def test_post_may_not_use_another_members_file(db):
    alice, bob, ws = _two_users_in_one_workspace(db)
    url = "https://cdn.example.com/alices-private.jpg"
    owned_media(db, user_id=alice.id, workspace_id=ws.id, url=url)
    with pytest.raises(AppError) as raised:
        media_library.require_allowed_media(db, user_id=bob.id, workspace_id=ws.id, media_url=url)
    assert raised.value.code == "MEDIA_NOT_IN_LIBRARY"


def test_post_may_not_use_an_arbitrary_external_url_but_may_use_a_stock_preset(db):
    alice, _bob, ws = _two_users_in_one_workspace(db)
    with pytest.raises(AppError) as raised:
        media_library.require_allowed_media(
            db, user_id=alice.id, workspace_id=ws.id, media_url="https://evil.example.net/x.jpg"
        )
    assert raised.value.code == "MEDIA_NOT_IN_LIBRARY"
    stock = media.STOCK_PRESETS[0]["url"]
    media_library.require_allowed_media(db, user_id=alice.id, workspace_id=ws.id, media_url=stock)  # no raise


def test_deleted_file_can_no_longer_be_attached(db):
    alice, _bob, ws = _two_users_in_one_workspace(db)
    url = "https://cdn.example.com/gone.jpg"
    asset_id = owned_media(db, user_id=alice.id, workspace_id=ws.id, url=url)
    media_library.delete_asset(db, user_id=alice.id, workspace_id=ws.id, asset_id=asset_id)
    with pytest.raises(AppError):
        media_library.require_allowed_media(db, user_id=alice.id, workspace_id=ws.id, media_url=url)


def test_create_post_refuses_a_foreign_file_before_writing_anything(db):
    alice, bob, ws = _two_users_in_one_workspace(db)
    url = "https://cdn.example.com/alices-two.jpg"
    owned_media(db, user_id=alice.id, workspace_id=ws.id, url=url)
    before = db.query(ContentPost).count()
    with pytest.raises(AppError) as raised:
        content.create_post(
            db, user_id=bob.id, workspace_id=ws.id, body="hi", account_ids=[], timezone="UTC", media_url=url
        )
    assert raised.value.code == "MEDIA_NOT_IN_LIBRARY"
    assert db.query(ContentPost).count() == before


# --- thumbnails ---------------------------------------------------------------------------------
def test_thumbnail_urls_are_built_from_the_public_id(monkeypatch):
    monkeypatch.setattr(get_settings(), "cloudinary_cloud_name", "demo", raising=False)
    image = MediaAsset(resource_type="image", public_id="p/one", url=PNG_URL)
    video = MediaAsset(resource_type="video", public_id="p/two", url="https://x/v.mp4")
    assert media_library.thumbnail_url(image).endswith("/image/upload/c_fill,w_320,h_320,q_auto,f_auto/p/one")
    assert media_library.thumbnail_url(video).endswith("/video/upload/so_0,c_fill,w_320,h_320,f_jpg/p/two.jpg")
    monkeypatch.setattr(get_settings(), "cloudinary_cloud_name", "", raising=False)
    assert media_library.thumbnail_url(image) is None


# --- database isolation -------------------------------------------------------------------------
def test_rls_hides_one_members_media_from_another_member(db):
    alice, bob, ws = _two_users_in_one_workspace(db)
    asset_id = owned_media(db, user_id=alice.id, workspace_id=ws.id, url="https://cdn.example.com/rls.jpg")
    db.commit()

    def visible_to(user_id):
        s = session_factory()()
        set_rls_user(s, user_id)
        try:
            return s.get(MediaAsset, asset_id) is not None
        finally:
            s.close()

    assert visible_to(alice.id) is True
    assert visible_to(bob.id) is False
