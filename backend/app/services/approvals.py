"""Human approval workflow. Only owners and admins can approve or reject."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, Unprocessable
from app.core.time import utcnow
from app.domain.enums import ApprovalDecision, PostStatus, Role
from app.domain.post_state import apply_transition
from app.models import ApprovalRequest, ContentPost
from app.models.base import new_id
from app.services.audit import record
from app.services.content import current_version
from app.services.notifications import notify, notify_approvers
from app.services.workspaces import get_post, require_member


def _pending_for_version(db: Session, post: ContentPost, version_number: int) -> ApprovalRequest | None:
    return db.scalar(
        select(ApprovalRequest).where(
            ApprovalRequest.post_id == post.id,
            ApprovalRequest.version_number == version_number,
            ApprovalRequest.decision == ApprovalDecision.PENDING,
        )
    )


def submit(db: Session, *, user_id: str, workspace_id: str, post_id: str, now: datetime | None = None) -> ContentPost:
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.WRITERS)
    post = get_post(db, workspace_id, post_id)
    if post.status != PostStatus.DRAFT:
        raise Conflict(
            f"Only drafts can be submitted for approval. This post is {post.status}.",
            code="NOT_A_DRAFT",
        )
    version = current_version(db, post)
    apply_transition(post, PostStatus.PENDING_APPROVAL)
    db.add(
        ApprovalRequest(
            id=new_id(),
            post_id=post.id,
            version_number=version.version_number,
            decision=ApprovalDecision.PENDING,
            requested_by_id=user_id,
            created_at=now,
        )
    )
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="approval.submitted",
        entity_type="content_post",
        entity_id=post.id,
        metadata={"version": version.version_number},
    )
    notify_approvers(
        db,
        workspace_id=workspace_id,
        exclude_user_id=user_id,
        kind="approval.requested",
        title="A post is waiting for approval",
        entity_id=post.id,
    )
    db.commit()
    return post


def approve(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    post_id: str,
    version_number: int,
    comment: str | None,
    now: datetime | None = None,
) -> ContentPost:
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.APPROVERS)
    post = get_post(db, workspace_id, post_id)
    if post.status != PostStatus.PENDING_APPROVAL:
        raise Conflict(
            f"Only content awaiting approval can be approved. This post is {post.status}.", code="NOT_PENDING"
        )
    if version_number != post.latest_version_number:
        # The reviewer saw an older version. Approving the new one would approve text nobody read.
        raise Conflict(
            "The content changed after it was shown to you. Review the latest version before approving.",
            code="STALE_VERSION",
            details={"latest_version": post.latest_version_number},
        )
    approval = _pending_for_version(db, post, version_number)
    if approval is None:
        raise Conflict("No pending approval exists for this version.", code="NO_PENDING_APPROVAL")

    approval.decision = ApprovalDecision.APPROVED
    approval.decided_by_id = user_id
    approval.decided_at = now
    approval.comment = comment
    post.approved_version_number = version_number
    apply_transition(post, PostStatus.APPROVED)
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="approval.approved",
        entity_type="content_post",
        entity_id=post.id,
        metadata={"version": version_number},
    )
    if post.created_by_id and post.created_by_id != user_id:
        notify(
            db,
            workspace_id=workspace_id,
            recipient_ids=[post.created_by_id],
            kind="approval.approved",
            title="Your post was approved",
            entity_type="content_post",
            entity_id=post.id,
        )
    db.commit()
    return post


def reject(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    post_id: str,
    comment: str,
    now: datetime | None = None,
) -> ContentPost:
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.APPROVERS)
    reason = comment.strip()
    if not reason:
        raise Unprocessable("A reason is required when rejecting content.", code="REASON_REQUIRED")
    post = get_post(db, workspace_id, post_id)
    if post.status != PostStatus.PENDING_APPROVAL:
        raise Conflict(
            f"Only content awaiting approval can be rejected. This post is {post.status}.", code="NOT_PENDING"
        )
    approval = _pending_for_version(db, post, post.latest_version_number)
    if approval is None:
        raise Conflict("No pending approval exists for this version.", code="NO_PENDING_APPROVAL")

    approval.decision = ApprovalDecision.REJECTED
    approval.decided_by_id = user_id
    approval.decided_at = now
    approval.comment = reason[:500]
    apply_transition(post, PostStatus.REJECTED)
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="approval.rejected",
        entity_type="content_post",
        entity_id=post.id,
        metadata={"version": post.latest_version_number},
    )
    if post.created_by_id and post.created_by_id != user_id:
        notify(
            db,
            workspace_id=workspace_id,
            recipient_ids=[post.created_by_id],
            kind="approval.rejected",
            title="Your post was rejected",
            entity_type="content_post",
            entity_id=post.id,
        )
    db.commit()
    return post


def withdraw(db: Session, *, user_id: str, workspace_id: str, post_id: str) -> ContentPost:
    require_member(db, user_id, workspace_id, Role.WRITERS)
    post = get_post(db, workspace_id, post_id)
    if post.status != PostStatus.PENDING_APPROVAL:
        raise Conflict("Only content awaiting approval can be withdrawn.", code="NOT_PENDING")
    approval = _pending_for_version(db, post, post.latest_version_number)
    if approval is not None:
        approval.decision = ApprovalDecision.SUPERSEDED
    apply_transition(post, PostStatus.DRAFT)
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="approval.withdrawn",
        entity_type="content_post",
        entity_id=post.id,
        metadata={"version": post.latest_version_number},
    )
    db.commit()
    return post
