"""Publishing job lifecycle: idempotent creation, cancellation, and manual resolution.

Job rules:
- Exactly one job exists per (post, approved version, account), enforced by a UNIQUE idempotency key.
- A job that needs review is never re-queued automatically. A person must confirm the outcome first.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import Conflict, NotFound, Unprocessable
from app.domain.enums import AccountStatus, AttemptOutcome, JobStatus, Role
from app.domain.platform_rules import body_for_platform, captions_of, validate_for_platform
from app.models import ContentPost, ContentVersion, PublishingAttempt, PublishingJob, SocialAccount
from app.models.base import new_id
from app.publishing.finalize import finalize_post
from app.services.audit import record
from app.services.workspaces import require_member


def idempotency_key(post_id: str, version_number: int, social_account_id: str) -> str:
    return f"pub:{post_id}:v{version_number}:{social_account_id}"


def target_ids(version: ContentVersion) -> list[str]:
    return list(json.loads(version.target_account_ids))


def next_attempt_number(db: Session, job_id: str) -> int:
    current = db.scalar(select(func.max(PublishingAttempt.attempt_number)).where(PublishingAttempt.job_id == job_id))
    return (current or 0) + 1


def ensure_jobs_for_version(
    db: Session,
    *,
    actor_user_id: str,
    post: ContentPost,
    version: ContentVersion,
    available_at: datetime,
    max_attempts: int,
) -> list[PublishingJob]:
    """Create or re-queue the jobs for an approved version. Safe to call repeatedly.

    Only accounts owned by the acting user can be scheduled or published. An approver who is not the
    owner cannot push another member's account to publish, even though they may approve the content.
    """
    jobs: list[PublishingJob] = []
    for account_id in target_ids(version):
        account = db.get(SocialAccount, account_id)
        if account is None or account.workspace_id != post.workspace_id or account.owner_user_id != actor_user_id:
            raise Unprocessable(
                "One or more selected accounts are not available to you. Choose accounts you connected.",
                code="ACCOUNT_NOT_FOUND",
            )
        if account.status != AccountStatus.CONNECTED:
            raise Unprocessable(
                f"Account {account.handle or account.display_name} is not connected. Reconnect it before publishing.",
                code="ACCOUNT_NOT_CONNECTED",
            )
        validate_for_platform(
            account.platform,
            body_for_platform(version.body, captions_of(version.platform_bodies), account.platform),
            version.media_type,
        )

        key = idempotency_key(post.id, version.version_number, account_id)
        job = db.scalar(select(PublishingJob).where(PublishingJob.idempotency_key == key))
        if job is None:
            job = PublishingJob(
                id=new_id(),
                workspace_id=post.workspace_id,
                post_id=post.id,
                social_account_id=account_id,
                version_number=version.version_number,
                idempotency_key=key,
                status=JobStatus.QUEUED,
                available_at=available_at,
                attempt_count=0,
                max_attempts=max_attempts,
            )
            try:
                with db.begin_nested():
                    db.add(job)
                    db.flush()
            except IntegrityError:
                # A concurrent request created the same job. Use the existing row.
                job = db.scalar(select(PublishingJob).where(PublishingJob.idempotency_key == key))
                if job is None:
                    raise
        elif job.status == JobStatus.NEEDS_REVIEW:
            raise Conflict(
                f"A previous publish to {account.platform} needs confirmation on the platform "
                "before it can be retried.",
                code="REVIEW_REQUIRED",
                details={"job_id": job.id},
            )
        elif job.status in JobStatus.REQUEUEABLE:
            job.status = JobStatus.QUEUED
            job.available_at = available_at
            job.attempt_count = 0
            job.max_attempts = max_attempts
            job.last_error_code = None
            job.last_error_message = None
            job.locked_by = None
            job.locked_until = None
            # A container from a failed or stale attempt is never reused. A fresh one is created.
            job.provider_container_id = None
        jobs.append(job)
    db.flush()
    return jobs


def cancel_active_jobs(db: Session, *, post_id: str, reason: str) -> int:
    """Cancel jobs that have not started. Jobs already in flight are left to the worker, which
    will check the post state before calling the platform."""
    jobs = db.scalars(
        select(PublishingJob).where(
            PublishingJob.post_id == post_id,
            PublishingJob.status.in_([JobStatus.QUEUED, JobStatus.RETRY_WAIT]),
        )
    ).all()
    for job in jobs:
        job.status = JobStatus.CANCELLED
        job.last_error_code = reason
        job.locked_by = None
        job.locked_until = None
    return len(jobs)


def cancel_jobs_for_account(db: Session, *, account: SocialAccount, reason: str, now: datetime) -> int:
    jobs = db.scalars(
        select(PublishingJob).where(
            PublishingJob.social_account_id == account.id,
            PublishingJob.status.in_([JobStatus.QUEUED, JobStatus.RETRY_WAIT]),
        )
    ).all()
    for job in jobs:
        job.status = JobStatus.CANCELLED
        job.last_error_code = reason
    return len(jobs)


def list_jobs(db: Session, *, user_id: str, workspace_id: str, post_id: str | None = None) -> list[PublishingJob]:
    require_member(db, user_id, workspace_id)
    stmt = select(PublishingJob).where(PublishingJob.workspace_id == workspace_id)
    if post_id:
        stmt = stmt.where(PublishingJob.post_id == post_id)
    return list(db.scalars(stmt.order_by(PublishingJob.created_at.desc()).limit(200)))


def get_job(db: Session, *, workspace_id: str, job_id: str) -> PublishingJob:
    job = db.scalar(select(PublishingJob).where(PublishingJob.id == job_id, PublishingJob.workspace_id == workspace_id))
    if job is None:
        raise NotFound("Publishing job not found.")
    return job


def list_attempts(db: Session, *, user_id: str, workspace_id: str, job_id: str) -> list[PublishingAttempt]:
    require_member(db, user_id, workspace_id)
    job = get_job(db, workspace_id=workspace_id, job_id=job_id)
    return list(
        db.scalars(
            select(PublishingAttempt)
            .where(PublishingAttempt.job_id == job.id)
            .order_by(PublishingAttempt.attempt_number)
        )
    )


def resolve_review(
    db: Session,
    *,
    user_id: str,
    workspace_id: str,
    job_id: str,
    outcome: str,
    provider_post_id: str | None,
    provider_post_url: str | None,
    now: datetime,
) -> PublishingJob:
    """A person confirms on the platform whether the post went live.

    PUBLISHED needs the platform post id so the record can be verified later. NOT_PUBLISHED lets
    the user publish again, using the same idempotency key.
    """
    require_member(db, user_id, workspace_id, Role.APPROVERS)
    job = get_job(db, workspace_id=workspace_id, job_id=job_id)
    if job.status != JobStatus.NEEDS_REVIEW:
        raise Conflict("This job does not need review.", code="NOT_IN_REVIEW")
    # Validate the decision before touching the session, so a rejected request leaves no trace.
    if outcome == "PUBLISHED" and not provider_post_id:
        raise Unprocessable("provider_post_id is required when confirming a published post.", code="MISSING_POST_ID")
    if outcome not in ("PUBLISHED", "NOT_PUBLISHED"):
        raise Unprocessable("outcome must be PUBLISHED or NOT_PUBLISHED.", code="INVALID_OUTCOME")

    db.add(
        PublishingAttempt(
            id=new_id(),
            job_id=job.id,
            attempt_number=next_attempt_number(db, job.id),
            started_at=now,
            finished_at=now,
            outcome=AttemptOutcome.MANUALLY_RESOLVED,
            response_json=json.dumps({"confirmed_by": user_id, "outcome": outcome}),
        )
    )

    if outcome == "PUBLISHED":
        job.status = JobStatus.SUCCEEDED
        job.provider_post_id = provider_post_id
        job.provider_post_url = provider_post_url
        job.published_at = now
        job.last_error_code = None
        job.last_error_message = None
    else:
        job.status = JobStatus.FAILED_PERMANENT
        job.last_error_code = "NOT_PUBLISHED_CONFIRMED"
        job.last_error_message = "A person confirmed the post is not live on the platform."
    job.locked_by = None
    job.locked_until = None

    post = db.get(ContentPost, job.post_id)
    if post is not None:
        finalize_post(db, post, now)
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="publishing.review_resolved",
        entity_type="publishing_job",
        entity_id=job.id,
        metadata={"outcome": outcome, "provider_post_id": provider_post_id},
    )
    db.commit()
    return job
