"""Derives a post's publishing outcome from its jobs.

A post becomes PUBLISHED only when every job for its approved version has SUCCEEDED, and each of
those jobs holds a provider post id confirmed by the platform. Submitting a request is never enough.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import JobStatus, PostStatus
from app.domain.post_state import apply_transition
from app.models import ContentPost, PublishingJob, SocialAccount
from app.services.notifications import notify


def approved_version_jobs(db: Session, post: ContentPost) -> list[PublishingJob]:
    if post.approved_version_number is None:
        return []
    return list(
        db.scalars(
            select(PublishingJob).where(
                PublishingJob.post_id == post.id,
                PublishingJob.version_number == post.approved_version_number,
            )
        )
    )


# Plain-language reasons shown to users. Internal codes, account IDs and provider messages never leave the server.
_REASON_TEXT: dict[str, str] = {
    "TOKEN_EXPIRED": "the connection needs to be renewed",
    "TOKEN_UNREADABLE": "the connection needs to be renewed",
    "ACCOUNT_NOT_CONNECTED": "the account is not connected",
    "ACCOUNT_DISCONNECTED": "the account is not connected",
    "PLATFORM_NOT_AVAILABLE": "this platform is not connected on the server yet",
    "PROVIDER_REJECTED": "the platform rejected this content",
    "RATE_LIMITED": "the platform rate limit was reached",
    "PROVIDER_UNAVAILABLE": "the platform was temporarily unavailable",
    "MAX_ATTEMPTS_EXCEEDED": "all automatic retries were used",
    "AMBIGUOUS_RESULT": "the platform did not confirm the result",
    "REVIEW_REQUIRED": "it needs a manual check before it can be retried",
}
_ACTION_TEXT: dict[str, str] = {
    "TOKEN_EXPIRED": "Reconnect the account, then retry.",
    "TOKEN_UNREADABLE": "Reconnect the account, then retry.",
    "ACCOUNT_NOT_CONNECTED": "Reconnect the account, then retry.",
    "ACCOUNT_DISCONNECTED": "Reconnect the account, then retry.",
    "PROVIDER_REJECTED": "Edit the content, then resubmit for approval.",
    "RATE_LIMITED": "Retry later.",
    "PROVIDER_UNAVAILABLE": "Retry later.",
    "MAX_ATTEMPTS_EXCEEDED": "Retry once the cause is fixed.",
    "AMBIGUOUS_RESULT": "Check the platform, then mark the result manually.",
    "REVIEW_REQUIRED": "Check the platform, then mark the result manually.",
}


def _platform_label(db: Session, account_id: str) -> str:
    account = db.get(SocialAccount, account_id)
    if account is None:
        return "A destination"
    return {"X": "X", "FACEBOOK": "Facebook", "INSTAGRAM": "Instagram", "LINKEDIN": "LinkedIn"}.get(
        account.platform, account.platform.title()
    )


def _describe_problem(db: Session, job: PublishingJob) -> str:
    label = _platform_label(db, job.social_account_id)
    if job.status == JobStatus.NEEDS_REVIEW:
        return f"{label}: {_REASON_TEXT['REVIEW_REQUIRED']}. {_ACTION_TEXT['REVIEW_REQUIRED']}"
    code = job.last_error_code or ""
    reason = _REASON_TEXT.get(code, "the platform did not confirm publishing")
    action = _ACTION_TEXT.get(code, "Retry the post or check the platform.")
    return f"{label}: {reason}. {action}"


def finalize_post(db: Session, post: ContentPost, now: datetime) -> None:
    """Recompute a post's status from its approved-version jobs. Idempotent.

    - Any job still open (active, or waiting for a person) keeps the post PUBLISHING.
    - PUBLISHED only when every job SUCCEEDED with a provider post id.
    - Otherwise FAILED, with a summary of what went wrong.
    """
    if post.status not in (PostStatus.PUBLISHING, PostStatus.FAILED):
        return
    jobs = approved_version_jobs(db, post)
    if not jobs:
        return

    open_jobs = any(job.status in JobStatus.ACTIVE or job.status == JobStatus.NEEDS_REVIEW for job in jobs)
    if open_jobs:
        if post.status == PostStatus.FAILED:
            apply_transition(post, PostStatus.PUBLISHING)
        return

    if all(job.status == JobStatus.SUCCEEDED and job.provider_post_id for job in jobs):
        apply_transition(post, PostStatus.PUBLISHED)
        post.published_at = now
        post.failure_summary = None
        _notify_author(db, post, kind="post.published", title="Your post was published")
        return

    problems = [_describe_problem(db, job) for job in jobs if job.status != JobStatus.SUCCEEDED]
    summary = " ".join(problems)[:2000]
    if post.status == PostStatus.PUBLISHING:
        apply_transition(post, PostStatus.FAILED)
    post.failure_summary = summary
    _notify_author(db, post, kind="post.failed", title="Your post could not be published")


def _notify_author(db: Session, post: ContentPost, *, kind: str, title: str) -> None:
    """Event-driven notification, written in the same transaction as the status change."""
    if post.created_by_id is None:
        return
    notify(
        db,
        workspace_id=post.workspace_id,
        recipient_ids=[post.created_by_id],
        kind=kind,
        title=title,
        entity_type="content_post",
        entity_id=post.id,
    )
