"""Content drafts and immutable versions."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.errors import Conflict, NotFound, Unprocessable
from app.core.time import utcnow
from app.domain.enums import AccountStatus, ApprovalDecision, PostStatus, Role
from app.domain.platform_rules import (
    PLATFORM_LABELS,
    body_for_platform,
    clean_platform_bodies,
    media_type_for_url,
    validate_for_platform,
)
from app.domain.post_state import EDITABLE, apply_transition
from app.domain.usage import POSTS_PER_MONTH
from app.models import ApprovalRequest, ContentPost, ContentVersion, SocialAccount
from app.models.base import new_id
from app.services import media_library, usage
from app.services.audit import record
from app.services.publishing_jobs import cancel_active_jobs
from app.services.workspaces import get_post, require_member

MAX_BODY_CHARS = 10_000
MAX_TARGETS = 20


def _validate_body(body: str) -> str:
    cleaned = body.strip()
    if not cleaned:
        raise Unprocessable("Post content cannot be empty.", code="EMPTY_BODY")
    if len(cleaned) > MAX_BODY_CHARS:
        raise Unprocessable(f"Post content exceeds {MAX_BODY_CHARS} characters.", code="BODY_TOO_LONG")
    return cleaned


def _validate_targets(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    account_ids: list[str],
    body: str,
    media_type: str | None,
    platform_bodies: dict[str, str] | None = None,
) -> list[str]:
    """Targets must be accounts the caller owns. Other members' accounts look like missing accounts.

    Each destination is validated with the text it will receive. Errors name the platform, so the caller can
    see the result for every destination, not one shared message.
    """
    unique = sorted(set(account_ids))
    if not unique:
        raise Unprocessable("Select at least one connected account.", code="NO_TARGETS")
    if len(unique) > MAX_TARGETS:
        raise Unprocessable(f"A post can target at most {MAX_TARGETS} accounts.", code="TOO_MANY_TARGETS")
    accounts = db.scalars(
        select(SocialAccount).where(
            SocialAccount.workspace_id == workspace_id,
            SocialAccount.owner_user_id == user_id,
            SocialAccount.id.in_(unique),
        )
    ).all()
    if len(accounts) != len(unique):
        raise Unprocessable(
            "One or more selected accounts are not available to you. Choose accounts you connected.",
            code="ACCOUNT_NOT_FOUND",
        )
    for account in accounts:
        if account.status != AccountStatus.CONNECTED:
            raise Unprocessable(
                f"Account {account.handle or account.display_name} is not connected.",
                code="ACCOUNT_NOT_CONNECTED",
            )
    selected_platforms = {a.platform for a in accounts}
    for platform in platform_bodies or {}:
        if platform not in selected_platforms:
            raise Unprocessable(
                f"{PLATFORM_LABELS.get(platform, platform)} has a caption but no selected account on it.",
                code="PLATFORM_BODY_NOT_SELECTED",
            )
    for account in accounts:
        text = body_for_platform(body, platform_bodies, account.platform)
        label = PLATFORM_LABELS.get(account.platform, account.platform)
        try:
            validate_for_platform(account.platform, text, media_type)
        except Unprocessable as exc:
            raise Unprocessable(
                f"{label}: {exc.message}",
                code=exc.code,
                details={"platform": account.platform, "account_id": account.id},
            ) from exc
    return unique


def content_hash(
    body: str,
    account_ids: list[str],
    media_url: str | None = None,
    platform_bodies: dict[str, str] | None = None,
) -> str:
    # Media and per-platform captions are part of the hash only when present, so existing hashes are unchanged.
    fields: dict[str, object] = {"body": body, "targets": account_ids}
    if media_url is not None:
        fields["media"] = media_url
    if platform_bodies:
        fields["platform_bodies"] = platform_bodies
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _add_version(
    db: Session,
    post: ContentPost,
    body: str,
    account_ids: list[str],
    user_id: str | None,
    media: tuple[str, str] | None = None,
    platform_bodies: dict[str, str] | None = None,
) -> ContentVersion:
    post.latest_version_number += 1
    media_url, media_type = media if media else (None, None)
    version = ContentVersion(
        id=new_id(),
        post_id=post.id,
        version_number=post.latest_version_number,
        body=body,
        target_account_ids=json.dumps(account_ids),
        content_hash=content_hash(body, account_ids, media_url, platform_bodies),
        platform_bodies=json.dumps(platform_bodies, sort_keys=True) if platform_bodies else None,
        media_url=media_url,
        media_type=media_type,
        created_by_id=user_id,
        created_at=utcnow(),
    )
    db.add(version)
    db.flush()
    return version


def current_version(db: Session, post: ContentPost) -> ContentVersion:
    version = db.scalar(
        select(ContentVersion).where(
            ContentVersion.post_id == post.id,
            ContentVersion.version_number == post.latest_version_number,
        )
    )
    if version is None:
        raise NotFound("Post version not found.")
    return version


def list_versions(db: Session, *, user_id: str, workspace_id: str, post_id: str) -> list[ContentVersion]:
    require_member(db, user_id, workspace_id)
    post = get_post(db, workspace_id, post_id)
    return list(
        db.scalars(
            select(ContentVersion).where(ContentVersion.post_id == post.id).order_by(ContentVersion.version_number)
        )
    )


def _media_for(media_url: str | None) -> tuple[str, str] | None:
    if media_url is None or not media_url.strip():
        return None
    cleaned = media_url.strip()
    return cleaned, media_type_for_url(cleaned)


def create_post(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    body: str,
    account_ids: list[str],
    timezone: str,
    media_url: str | None = None,
    platform_bodies: dict[str, str] | None = None,
) -> ContentPost:
    require_member(db, user_id, workspace_id, Role.WRITERS)
    usage.enforce(db, workspace_id=workspace_id, metric=POSTS_PER_MONTH)
    body = _validate_body(body)
    captions = clean_platform_bodies(platform_bodies)
    media = _media_for(media_url)
    media_library.require_allowed_media(
        db, user_id=user_id, workspace_id=workspace_id, media_url=media[0] if media else None
    )
    targets = _validate_targets(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        account_ids=account_ids,
        body=body,
        media_type=media[1] if media else None,
        platform_bodies=captions,
    )

    post = ContentPost(
        id=new_id(),
        workspace_id=workspace_id,
        created_by_id=user_id,
        status=PostStatus.DRAFT,
        latest_version_number=0,
        timezone=timezone,
    )
    db.add(post)
    db.flush()
    _add_version(db, post, body, targets, user_id, media, captions)
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="content.created",
        entity_type="content_post",
        entity_id=post.id,
        metadata={"version": 1, "targets": len(targets)},
    )
    db.commit()
    return post


def edit_post(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    post_id: str,
    body: str,
    account_ids: list[str],
    now: datetime | None = None,
    media_url: str | None = None,
    platform_bodies: dict[str, str] | None = None,
) -> ContentPost:
    """Create a new version. Any non-draft post returns to DRAFT and its approval is invalidated."""
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.WRITERS)
    post = get_post(db, workspace_id, post_id)
    _media = _media_for(media_url)
    media_library.require_allowed_media(
        db, user_id=user_id, workspace_id=workspace_id, media_url=_media[0] if _media else None
    )
    if post.status not in EDITABLE:
        raise Conflict(
            f"Content in status {post.status} cannot be edited.",
            code="NOT_EDITABLE",
            details={"status": post.status},
        )
    body = _validate_body(body)
    captions = clean_platform_bodies(platform_bodies)
    media = _media_for(media_url)
    targets = _validate_targets(
        db,
        user_id=user_id,
        workspace_id=workspace_id,
        account_ids=account_ids,
        body=body,
        media_type=media[1] if media else None,
        platform_bodies=captions,
    )

    invalidated_approval = post.status != PostStatus.DRAFT
    if invalidated_approval:
        cancelled = cancel_active_jobs(db, post_id=post.id, reason="CONTENT_EDITED")
        db.execute(
            update(ApprovalRequest)
            .where(ApprovalRequest.post_id == post.id, ApprovalRequest.decision == ApprovalDecision.PENDING)
            .values(decision=ApprovalDecision.SUPERSEDED)
        )
        apply_transition(post, PostStatus.DRAFT)
        post.approved_version_number = None
        post.scheduled_at = None
        post.failure_summary = None
    else:
        cancelled = 0

    version = _add_version(db, post, body, targets, user_id, media, captions)
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="content.edited",
        entity_type="content_post",
        entity_id=post.id,
        metadata={
            "version": version.version_number,
            "approval_invalidated": invalidated_approval,
            "cancelled_jobs": cancelled,
        },
    )
    db.commit()
    return post


def list_posts(db: Session, *, user_id: str, workspace_id: str, status: str | None = None) -> list[ContentPost]:
    require_member(db, user_id, workspace_id)
    stmt = select(ContentPost).where(ContentPost.workspace_id == workspace_id)
    if status:
        stmt = stmt.where(ContentPost.status == status)
    return list(db.scalars(stmt.order_by(ContentPost.updated_at.desc()).limit(200)))


def get_post_for_reader(db: Session, *, user_id: str, workspace_id: str, post_id: str) -> ContentPost:
    require_member(db, user_id, workspace_id)
    return get_post(db, workspace_id, post_id)
