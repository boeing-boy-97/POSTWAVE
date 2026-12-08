"""Scheduling, immediate publishing, rescheduling and cancellation of approved content.

Every action runs in a single transaction: the post status, the publishing jobs and the audit
record are written together or not at all.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, Unprocessable
from app.core.time import require_aware_utc, utcnow
from app.domain.enums import ApprovalDecision, PostStatus, Role
from app.domain.post_state import TERMINAL, apply_transition
from app.models import ApprovalRequest, ContentPost, ContentVersion
from app.services.audit import record
from app.services.content import current_version
from app.services.publishing_jobs import cancel_active_jobs, ensure_jobs_for_version
from app.services.workspaces import get_post, require_member

MIN_SCHEDULE_LEAD = timedelta(minutes=1)


def _require_approved_version(post: ContentPost, version: ContentVersion) -> None:
    if post.approved_version_number != version.version_number:
        raise Conflict("This content has no approved version. Approve it first.", code="NOT_APPROVED")


def _schedule_in_session(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    post: ContentPost,
    scheduled_at: datetime,
    now: datetime,
) -> datetime:
    when = require_aware_utc(scheduled_at, "scheduled_at")
    if when < now + MIN_SCHEDULE_LEAD:
        raise Unprocessable("scheduled_at must be at least one minute in the future.", code="SCHEDULE_IN_PAST")
    if post.status != PostStatus.APPROVED:
        raise Conflict(f"Only approved content can be scheduled. This post is {post.status}.", code="NOT_APPROVED")

    version = current_version(db, post)
    _require_approved_version(post, version)
    apply_transition(post, PostStatus.SCHEDULED)
    post.scheduled_at = when
    ensure_jobs_for_version(
        db,
        actor_user_id=user_id,
        post=post,
        version=version,
        available_at=when,
        max_attempts=get_settings().worker_max_attempts,
    )
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="publishing.scheduled",
        entity_type="content_post",
        entity_id=post.id,
        metadata={"scheduled_at": when.isoformat(), "version": version.version_number},
    )
    return when


def schedule(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    post_id: str,
    scheduled_at: datetime,
    now: datetime | None = None,
) -> datetime:
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.APPROVERS)
    post = get_post(db, workspace_id, post_id)
    when = _schedule_in_session(
        db, user_id=user_id, workspace_id=workspace_id, post=post, scheduled_at=scheduled_at, now=now
    )
    db.commit()
    return when


def reschedule(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    post_id: str,
    scheduled_at: datetime,
    now: datetime | None = None,
) -> datetime:
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.APPROVERS)
    post = get_post(db, workspace_id, post_id)
    if post.status != PostStatus.SCHEDULED:
        raise Conflict(f"Only scheduled content can be rescheduled. This post is {post.status}.", code="NOT_SCHEDULED")

    cancel_active_jobs(db, post_id=post.id, reason="RESCHEDULED")
    apply_transition(post, PostStatus.APPROVED)
    post.scheduled_at = None
    when = _schedule_in_session(
        db, user_id=user_id, workspace_id=workspace_id, post=post, scheduled_at=scheduled_at, now=now
    )
    db.commit()
    return when


def publish_now(db: Session, *, user_id: str, workspace_id: str, post_id: str, now: datetime | None = None) -> None:
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.APPROVERS)
    post = get_post(db, workspace_id, post_id)
    if post.status not in (PostStatus.APPROVED, PostStatus.FAILED):
        raise Conflict(
            f"Only approved content, or content whose publish failed, can be published. This post is {post.status}.",
            code="NOT_PUBLISHABLE",
        )
    version = current_version(db, post)
    _require_approved_version(post, version)

    apply_transition(post, PostStatus.PUBLISHING)
    post.failure_summary = None
    ensure_jobs_for_version(
        db,
        actor_user_id=user_id,
        post=post,
        version=version,
        available_at=now,
        max_attempts=get_settings().worker_max_attempts,
    )
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="publishing.requested",
        entity_type="content_post",
        entity_id=post.id,
        metadata={"version": version.version_number},
    )
    db.commit()


def cancel(db: Session, *, user_id: str, workspace_id: str, post_id: str) -> None:
    require_member(db, user_id, workspace_id, Role.WRITERS)
    post = get_post(db, workspace_id, post_id)
    if post.status == PostStatus.PUBLISHING:
        raise Conflict("Publishing is already in progress and cannot be cancelled.", code="PUBLISHING_IN_PROGRESS")
    if post.status in TERMINAL:
        raise Conflict(f"This content is already {post.status} and cannot be cancelled.", code="NOT_CANCELLABLE")

    cancelled_jobs = cancel_active_jobs(db, post_id=post.id, reason="USER_CANCELLED")
    pending = db.scalars(
        select(ApprovalRequest).where(
            ApprovalRequest.post_id == post.id, ApprovalRequest.decision == ApprovalDecision.PENDING
        )
    )
    for approval in pending:
        approval.decision = ApprovalDecision.SUPERSEDED
    apply_transition(post, PostStatus.CANCELLED)
    post.scheduled_at = None
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="content.cancelled",
        entity_type="content_post",
        entity_id=post.id,
        metadata={"cancelled_jobs": cancelled_jobs},
    )
    db.commit()
