"""Per-platform captions: each destination is validated and published with its own text.

Mock tests. The publishing worker runs against the test-only FakeConnector. No provider is contacted.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.errors import AppError, Unprocessable
from app.core.time import utcnow
from app.domain.enums import AccountStatus, JobStatus
from app.domain.platform_rules import (
    CAPTION_LIMITS,
    body_for_platform,
    captions_of,
    clean_platform_bodies,
    validate_for_platform,
)
from app.integrations.base import TokenSet
from app.integrations.registry import override_connectors
from app.models import ContentPost, PublishingJob, SocialAccount, Workspace
from app.models.base import new_id
from app.publishing import worker
from app.schemas import PostCreateIn
from app.services import accounts, approvals, content, scheduling
from app.services.auth import signup
from tests.fakes import FakeConnector

T0 = utcnow().replace(microsecond=0)
SCHEDULE_AT = T0 + timedelta(hours=1)
AFTER = SCHEDULE_AT + timedelta(seconds=5)


def _account(db, ws: Workspace, platform: str, owner_id: str) -> SocialAccount:
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform=platform,
        provider_account_id=f"pid-{platform}",
        display_name=f"{platform} brand",
        handle="@brand",
        scopes="publish",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=owner_id,
    )
    db.add(account)
    db.flush()
    accounts.store_tokens(db, account, TokenSet(access_token="access", refresh_token="r", expires_at=None), utcnow())
    db.commit()
    return account


@pytest.fixture()
def team(db):
    user, ws = signup(db, email="cap@example.com", password="long-enough-pw", name="Cap", workspace_name="Caps")
    db.commit()
    bluesky = _account(db, ws, "BLUESKY", user.id)
    x = _account(db, ws, "X", user.id)
    return user, ws, bluesky, x


# --- rules (pure) -------------------------------------------------------------------------------
def test_blank_captions_are_dropped_and_empty_input_means_none():
    assert clean_platform_bodies(None) is None
    assert clean_platform_bodies({}) is None
    assert clean_platform_bodies({"X": "   "}) is None
    assert clean_platform_bodies({"X": "  short  ", "BLUESKY": ""}) == {"X": "short"}


def test_unknown_platform_and_oversize_captions_are_refused():
    with pytest.raises(Unprocessable) as unknown:
        clean_platform_bodies({"MYSPACE": "hi"})
    assert unknown.value.code == "PLATFORM_BODY_INVALID"
    with pytest.raises(Unprocessable):
        clean_platform_bodies({"X": "x" * 10_001})


def test_destination_uses_its_own_caption_or_the_master_text():
    assert body_for_platform("master", {"X": "short for X"}, "X") == "short for X"
    assert body_for_platform("master", {"X": "short for X"}, "BLUESKY") == "master"
    assert body_for_platform("master", None, "X") == "master"
    assert captions_of(None) is None
    assert captions_of('{"X": "a"}') == {"X": "a"}


def test_character_limits_are_per_platform_and_named_in_the_error():
    assert CAPTION_LIMITS["X"] == 280
    with pytest.raises(Unprocessable) as raised:
        validate_for_platform("X", "x" * 281, None)
    assert raised.value.code == "CAPTION_TOO_LONG"
    assert raised.value.message.startswith("X captions")
    validate_for_platform("X", "x" * 280, None)  # exactly at the limit is allowed


def test_schema_accepts_platform_captions_and_rejects_too_many():
    body = PostCreateIn(body="hi", account_ids=["a"], platform_bodies={"X": "short"})
    assert body.platform_bodies == {"X": "short"}
    with pytest.raises(ValidationError):
        PostCreateIn(body="hi", account_ids=["a"], platform_bodies={f"P{i}": "x" for i in range(11)})


# --- service: validation and storage ------------------------------------------------------------
def test_each_destination_is_validated_with_its_own_text(db, team):
    user, ws, bluesky, x = team
    master = "A reasonable shared message."
    # The shared text is fine for both. The X override is too long for X only.
    with pytest.raises(Unprocessable) as raised:
        content.create_post(
            db,
            user_id=user.id,
            workspace_id=ws.id,
            body=master,
            account_ids=[bluesky.id, x.id],
            timezone="UTC",
            platform_bodies={"X": "x" * 281},
        )
    assert raised.value.code == "CAPTION_TOO_LONG"
    assert raised.value.details == {"platform": "X", "account_id": x.id}
    assert raised.value.message.startswith("X: ")
    assert db.query(ContentPost).count() == 0  # nothing was written


def test_caption_for_an_unselected_platform_is_refused(db, team):
    user, ws, bluesky, _x = team
    with pytest.raises(Unprocessable) as raised:
        content.create_post(
            db,
            user_id=user.id,
            workspace_id=ws.id,
            body="hi",
            account_ids=[bluesky.id],
            timezone="UTC",
            platform_bodies={"X": "short for X"},
        )
    assert raised.value.code == "PLATFORM_BODY_NOT_SELECTED"


def test_captions_are_stored_on_the_version_and_change_the_hash(db, team):
    user, ws, bluesky, x = team
    plain = content.create_post(
        db, user_id=user.id, workspace_id=ws.id, body="hi", account_ids=[bluesky.id, x.id], timezone="UTC"
    )
    with_captions = content.create_post(
        db,
        user_id=user.id,
        workspace_id=ws.id,
        body="hi",
        account_ids=[bluesky.id, x.id],
        timezone="UTC",
        platform_bodies={"X": "shorter for X"},
    )
    plain_v = content.current_version(db, plain)
    caps_v = content.current_version(db, with_captions)
    assert plain_v.platform_bodies is None
    assert captions_of(caps_v.platform_bodies) == {"X": "shorter for X"}
    assert plain_v.content_hash != caps_v.content_hash
    # Text without captions keeps the hash it had before this change.
    assert plain_v.content_hash == content.content_hash("hi", sorted([bluesky.id, x.id]), None)


def test_editing_validates_and_replaces_the_captions(db, team):
    user, ws, bluesky, x = team
    post = content.create_post(
        db, user_id=user.id, workspace_id=ws.id, body="hi", account_ids=[bluesky.id, x.id], timezone="UTC"
    )
    content.edit_post(
        db,
        user_id=user.id,
        workspace_id=ws.id,
        post_id=post.id,
        body="hi",
        account_ids=[bluesky.id, x.id],
        platform_bodies={"X": "edited for X"},
    )
    assert captions_of(content.current_version(db, post).platform_bodies) == {"X": "edited for X"}
    with pytest.raises(AppError) as raised:
        content.edit_post(
            db,
            user_id=user.id,
            workspace_id=ws.id,
            post_id=post.id,
            body="hi",
            account_ids=[bluesky.id, x.id],
            platform_bodies={"X": "x" * 300},
        )
    assert raised.value.code == "CAPTION_TOO_LONG"


# --- publishing: each destination gets its own text ---------------------------------------------
def _publish_once(db, user, ws, post):
    approvals.submit(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
    approvals.approve(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, version_number=1, comment=None)
    scheduling.schedule(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, scheduled_at=SCHEDULE_AT, now=T0)
    worker.run_once(db, now=AFTER, worker_id="cap-test")


def test_worker_sends_each_account_its_own_caption(db, team):
    user, ws, bluesky, _x = team
    fake = FakeConnector()
    with override_connectors(fake):  # FakeConnector is registered as BLUESKY, the only platform it serves
        post = content.create_post(
            db,
            user_id=user.id,
            workspace_id=ws.id,
            body="Shared text",
            account_ids=[bluesky.id],
            timezone="UTC",
            platform_bodies={"BLUESKY": "Bluesky-specific text"},
        )
        _publish_once(db, user, ws, post)
    assert [c.body for c in fake.publish_calls] == ["Bluesky-specific text"]
    job = db.scalars(select(PublishingJob).where(PublishingJob.post_id == post.id)).one()
    assert job.status == JobStatus.SUCCEEDED


def test_worker_sends_the_shared_text_when_no_caption_is_set(db, team):
    user, ws, bluesky, _x = team
    fake = FakeConnector()
    with override_connectors(fake):
        post = content.create_post(
            db, user_id=user.id, workspace_id=ws.id, body="Shared text", account_ids=[bluesky.id], timezone="UTC"
        )
        _publish_once(db, user, ws, post)
    assert [c.body for c in fake.publish_calls] == ["Shared text"]
