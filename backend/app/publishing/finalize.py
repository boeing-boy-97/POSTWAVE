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
from app.models import ContentPost, PublishingJob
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

    problems = [
        f"{job.social_account_id}: {job.status}" + (f" ({job.last_error_code})" if job.last_error_code else "")
        for job in jobs
        if job.status != JobStatus.SUCCEEDED
    ]
    summary = "; ".join(problems)[:2000]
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
