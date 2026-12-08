"""Publishing worker: claims due jobs, calls the platform connector, and records what happened.

Safety rules:
1. A job is claimed under a lease (locked_by / locked_until). Expired leases are detected and
   the job's outcome is treated as unknown.
2. Any unknown outcome (timeout, lost lease, unexpected exception, success without a post id)
   moves the job to RECONCILING. The worker must look the post up by idempotency key before it
   publishes again. It never blindly retries a publish call.
3. A post is marked PUBLISHED only when every job for the approved version has SUCCEEDED with a
   platform post id. Sending the request is not enough.
4. Each job re-checks that its post is still PUBLISHING and its version is still the approved one,
   so edits and cancellations take effect even for jobs that were already queued.
"""

from __future__ import annotations

import json
import logging
import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.time import utcnow
from app.domain.enums import AccountStatus, AttemptOutcome, JobStatus, PostStatus, Role
from app.domain.platform_rules import body_for_platform, captions_of
from app.domain.post_state import apply_transition
from app.integrations.base import (
    Connector,
    ProviderAmbiguous,
    ProviderAuthError,
    ProviderError,
    ProviderPending,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTransient,
    PublishRequest,
    PublishResult,
    TokenSet,
    UnsupportedCapability,
)
from app.integrations.registry import get_connector
from app.models import ContentPost, ContentVersion, OAuthState, PublishingAttempt, PublishingJob, SocialAccount
from app.models.base import new_id
from app.publishing.finalize import finalize_post
from app.security.vault import VaultError, get_vault
from app.services.accounts import active_token, store_tokens
from app.services.publishing_jobs import next_attempt_number
from app.services.workspaces import membership_for

logger = logging.getLogger("socialpilot.worker")

BACKOFF_BASE_SECONDS = 30
BACKOFF_CAP_SECONDS = 3600
# A container still processing is polled again after this delay. Polls do not count as failures.
PROCESSING_POLL_SECONDS = 30
MAX_PROCESSING_POLLS = 60  # about 30 minutes; Instagram containers expire well before a day
_MAX_RESPONSE_CHARS = 4000
_SENSITIVE_RESPONSE_KEYS = ("token", "secret", "password", "authorization")


_JITTER_RNG = random.Random()  # noqa: S311 - retry jitter spreads load; it is not a security value


def backoff_seconds(attempt_count: int, rng: random.Random | None = None) -> int:
    """Exponential backoff with up to 10% jitter, capped at one hour."""
    base = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * (2 ** max(0, attempt_count - 1)))
    jitter = (rng or _JITTER_RNG).uniform(0, 0.1) * base
    return int(base + jitter)


def _sanitize_response(raw: dict[str, Any] | None) -> str | None:
    if not raw:
        return None
    clean = {k: v for k, v in raw.items() if not any(s in k.lower() for s in _SENSITIVE_RESPONSE_KEYS)}
    return json.dumps(clean, default=str)[:_MAX_RESPONSE_CHARS]


# ---------------------------------------------------------------------------
# Scheduler: move due scheduled posts into publishing.
# ---------------------------------------------------------------------------
def promote_due_schedules(db: Session, now: datetime) -> int:
    posts = db.scalars(
        select(ContentPost)
        .where(ContentPost.status == PostStatus.SCHEDULED, ContentPost.scheduled_at <= now)
        .with_for_update(skip_locked=True)
    ).all()
    for post in posts:
        apply_transition(post, PostStatus.PUBLISHING)
    db.commit()
    return len(posts)


def purge_expired_oauth_states(db: Session, now: datetime) -> int:
    cutoff = now - timedelta(days=1)
    rows = db.scalars(select(OAuthState).where(OAuthState.expires_at < cutoff)).all()
    for row in rows:
        db.delete(row)
    db.commit()
    return len(rows)


# ---------------------------------------------------------------------------
# Claiming
# ---------------------------------------------------------------------------
def _close_open_attempt(db: Session, job: PublishingJob, now: datetime, outcome: str, code: str) -> None:
    open_attempt = db.scalar(
        select(PublishingAttempt)
        .where(PublishingAttempt.job_id == job.id, PublishingAttempt.finished_at.is_(None))
        .order_by(PublishingAttempt.attempt_number.desc())
    )
    if open_attempt is not None:
        open_attempt.finished_at = now
        open_attempt.outcome = outcome
        open_attempt.error_code = code


def _claim_one(db: Session, now: datetime, worker_id: str, lease_seconds: int) -> PublishingJob | None:
    available = and_(
        PublishingJob.status.in_([JobStatus.QUEUED, JobStatus.RETRY_WAIT, JobStatus.RECONCILING]),
        PublishingJob.available_at <= now,
        or_(PublishingJob.locked_until.is_(None), PublishingJob.locked_until <= now),
    )
    lease_expired = and_(PublishingJob.status == JobStatus.IN_PROGRESS, PublishingJob.locked_until <= now)

    for _ in range(20):
        job = db.scalar(
            select(PublishingJob)
            .where(or_(available, lease_expired))
            .order_by(PublishingJob.available_at, PublishingJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            db.rollback()
            return None

        if job.status == JobStatus.IN_PROGRESS:
            # The worker holding this job died mid-request. The outcome is unknown.
            _close_open_attempt(db, job, now, AttemptOutcome.AMBIGUOUS, "LEASE_EXPIRED")
            job.status = JobStatus.RECONCILING
        elif job.status == JobStatus.RECONCILING and job.locked_until is not None:
            # A reconciliation worker died. Count it so a crashing lookup cannot loop forever.
            _close_open_attempt(db, job, now, AttemptOutcome.RECONCILE_ERROR, "LEASE_EXPIRED")
            job.attempt_count += 1
            if job.attempt_count > job.max_attempts:
                _set_needs_review(job, now, "LEASE_EXPIRED", "Worker stopped repeatedly while confirming this post.")
                _finalize_for(db, job, now)
                db.commit()
                continue
        elif job.status in (JobStatus.QUEUED, JobStatus.RETRY_WAIT):
            job.status = JobStatus.IN_PROGRESS
            job.attempt_count += 1

        job.locked_by = worker_id
        job.locked_until = now + timedelta(seconds=lease_seconds)
        db.add(
            PublishingAttempt(
                id=new_id(),
                job_id=job.id,
                attempt_number=next_attempt_number(db, job.id),
                started_at=now,
            )
        )
        db.commit()
        return job
    db.rollback()
    return None


# ---------------------------------------------------------------------------
# Job outcome helpers
# ---------------------------------------------------------------------------
def _release(job: PublishingJob) -> None:
    job.locked_by = None
    job.locked_until = None


def _close(
    db: Session,
    job: PublishingJob,
    now: datetime,
    *,
    status: str,
    outcome: str,
    code: str | None,
    message: str | None = None,
    response: dict[str, Any] | None = None,
) -> None:
    job.status = status
    job.last_error_code = code
    job.last_error_message = message[:2000] if message else None
    _release(job)
    attempt = db.scalar(
        select(PublishingAttempt)
        .where(PublishingAttempt.job_id == job.id, PublishingAttempt.finished_at.is_(None))
        .order_by(PublishingAttempt.attempt_number.desc())
    )
    if attempt is not None:
        attempt.finished_at = now
        attempt.outcome = outcome
        attempt.error_code = code
        attempt.error_message = message[:2000] if message else None
        attempt.response_json = _sanitize_response(response)


def _set_needs_review(job: PublishingJob, now: datetime, code: str, message: str) -> None:
    job.status = JobStatus.NEEDS_REVIEW
    job.last_error_code = code
    job.last_error_message = message
    _release(job)


def _retry_or_fail(
    db: Session, job: PublishingJob, now: datetime, *, outcome: str, code: str, message: str, delay: int
) -> None:
    if job.attempt_count >= job.max_attempts:
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=outcome,
            code="MAX_ATTEMPTS_EXCEEDED",
            message=f"{message} Retry budget exhausted.",
        )
        return
    _close(db, job, now, status=JobStatus.RETRY_WAIT, outcome=outcome, code=code, message=message)
    job.available_at = now + timedelta(seconds=delay)


def _mark_succeeded(db: Session, job: PublishingJob, now: datetime, result: PublishResult, outcome: str) -> None:
    job.provider_post_id = result.provider_post_id
    job.provider_post_url = result.provider_post_url
    job.published_at = now
    job.last_error_code = None
    job.last_error_message = None
    _close(db, job, now, status=JobStatus.SUCCEEDED, outcome=outcome, code=None, response=result.raw)


def _finalize_for(db: Session, job: PublishingJob, now: datetime) -> None:
    post = db.get(ContentPost, job.post_id)
    if post is not None:
        finalize_post(db, post, now)


def _usable_access_token(db: Session, account: SocialAccount, connector: Connector, now: datetime) -> str:
    row = active_token(db, account.id)
    if row is None:
        raise ProviderAuthError("No active token is stored for this account. Reconnect it.")
    vault = get_vault()
    if row.access_expires_at is not None and row.access_expires_at <= now + connector.REFRESH_MARGIN:
        if row.refresh_token_ct is None:
            raise ProviderAuthError("The access token expired and cannot be refreshed. Reconnect the account.")
        refresh = vault.decrypt(row.refresh_token_ct, context=f"oauth_token:{row.id}:refresh")
        try:
            refreshed = connector.refresh_token(refresh)
        except UnsupportedCapability as exc:
            raise ProviderAuthError("This platform does not support token refresh. Reconnect the account.") from exc
        if refreshed.refresh_token is None:
            refreshed = TokenSet(
                access_token=refreshed.access_token,
                refresh_token=refresh,
                expires_at=refreshed.expires_at,
                scopes=refreshed.scopes,
            )
        store_tokens(db, account, refreshed, now)
        db.flush()
        row = active_token(db, account.id)
        assert row is not None
    return vault.decrypt(row.access_token_ct, context=f"oauth_token:{row.id}:access")


# ---------------------------------------------------------------------------
# Processing
# ---------------------------------------------------------------------------
def _owner_problem(db: Session, account: SocialAccount) -> str | None:
    """Return an error code if the account's owner can no longer publish through it."""
    if account.owner_user_id is None:
        return "ACCOUNT_OWNER_UNRESOLVED"
    membership = membership_for(db, account.owner_user_id, account.workspace_id)
    if membership is None or membership.role not in Role.APPROVERS:
        return "ACCOUNT_OWNER_UNAVAILABLE"
    return None


def process_job(db: Session, job: PublishingJob, now: datetime) -> None:
    post = db.get(ContentPost, job.post_id)
    account = db.get(SocialAccount, job.social_account_id)

    # Invariants: post still publishing, and this is still the approved version.
    if post is None or post.status != PostStatus.PUBLISHING or post.approved_version_number != job.version_number:
        _close(
            db,
            job,
            now,
            status=JobStatus.CANCELLED,
            outcome=AttemptOutcome.CANCELLED,
            code="APPROVAL_NO_LONGER_VALID",
            message="The content was changed, cancelled or rescheduled before this publish ran.",
        )
        _finalize_for(db, job, now)
        db.commit()
        return

    if account is None or account.status != AccountStatus.CONNECTED:
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.AUTH_ERROR,
            code="ACCOUNT_NOT_CONNECTED",
            message="The account is no longer connected. Reconnect it and publish again.",
        )
        _finalize_for(db, job, now)
        db.commit()
        return

    owner_problem = _owner_problem(db, account)
    if owner_problem is not None:
        # Ownership is checked again at execution time. No token is read and no provider is called.
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.AUTH_ERROR,
            code=owner_problem,
            message="This account no longer has an active owner in the workspace. Reconnect it to publish.",
        )
        _finalize_for(db, job, now)
        db.commit()
        return

    connector = get_connector(account.platform)
    if connector is None:
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.REJECTED,
            code="PLATFORM_NOT_AVAILABLE",
            message=f"{account.platform} publishing is not connected to its official API yet.",
        )
        _finalize_for(db, job, now)
        db.commit()
        return

    attempt_delay = backoff_seconds(job.attempt_count)
    try:
        token = _usable_access_token(db, account, connector, now)
    except ProviderAuthError as exc:
        account.status = AccountStatus.ACTION_REQUIRED
        _notify_reconnect(db, account)
        account.last_error_code = ProviderAuthError.code
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.AUTH_ERROR,
            code=ProviderAuthError.code,
            message=exc.message,
        )
        _finalize_for(db, job, now)
        db.commit()
        return
    except VaultError:
        account.status = AccountStatus.ACTION_REQUIRED
        _notify_reconnect(db, account)
        account.last_error_code = "TOKEN_UNREADABLE"
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.AUTH_ERROR,
            code="TOKEN_UNREADABLE",
            message="The stored token could not be decrypted. Reconnect the account.",
        )
        _finalize_for(db, job, now)
        db.commit()
        return
    except ProviderError as exc:
        _retry_or_fail(
            db,
            job,
            now,
            outcome=AttemptOutcome.TRANSIENT_ERROR,
            code=exc.code,
            message=exc.message,
            delay=attempt_delay,
        )
        _finalize_for(db, job, now)
        db.commit()
        return

    if job.status == JobStatus.RECONCILING:
        _reconcile(db, job, account, connector, token, now)
    else:
        _publish(db, job, post, account, connector, token, now, attempt_delay)

    _finalize_for(db, job, now)
    db.commit()


def _publish(
    db: Session,
    job: PublishingJob,
    post: ContentPost,
    account: SocialAccount,
    connector: Connector,
    token: str,
    now: datetime,
    delay: int,
) -> None:
    version = db.scalar(
        select(ContentVersion).where(
            ContentVersion.post_id == post.id, ContentVersion.version_number == job.version_number
        )
    )
    if version is None:
        _close(db, job, now, status=JobStatus.FAILED_PERMANENT, outcome=AttemptOutcome.REJECTED, code="VERSION_MISSING")
        return
    try:
        result = connector.publish(
            token,
            account.provider_account_id,
            PublishRequest(
                body=body_for_platform(version.body, captions_of(version.platform_bodies), account.platform),
                idempotency_key=job.idempotency_key,
                media_url=version.media_url,
                media_type=version.media_type,
                container_id=job.provider_container_id,
            ),
        )
        if not result.provider_post_id:
            raise ProviderAmbiguous("The platform reported success without returning a post id.")
        _mark_succeeded(db, job, now, result, AttemptOutcome.SUCCESS)
    except ProviderPending as exc:
        _set_processing(db, job, now, exc)
    except ProviderAmbiguous as exc:
        _close(
            db,
            job,
            now,
            status=JobStatus.RECONCILING,
            outcome=AttemptOutcome.AMBIGUOUS,
            code=exc.code,
            message=exc.message,
        )
        job.available_at = now
    except ProviderRateLimited as exc:
        _retry_or_fail(
            db,
            job,
            now,
            outcome=AttemptOutcome.RATE_LIMITED,
            code=exc.code,
            message=exc.message,
            delay=max(exc.retry_after or 0, delay),
        )
    except ProviderTransient as exc:
        _retry_or_fail(
            db, job, now, outcome=AttemptOutcome.TRANSIENT_ERROR, code=exc.code, message=exc.message, delay=delay
        )
    except ProviderAuthError as exc:
        account.status = AccountStatus.ACTION_REQUIRED
        _notify_reconnect(db, account)
        account.last_error_code = exc.code
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.AUTH_ERROR,
            code=exc.code,
            message=exc.message,
        )
    except ProviderRejected as exc:
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.REJECTED,
            code=exc.code,
            message=exc.message,
        )
    except UnsupportedCapability as exc:
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.REJECTED,
            code="PLATFORM_NOT_AVAILABLE",
            message=str(exc),
        )
    except ProviderError as exc:
        # Unknown provider error: the request may have been accepted. Treat as ambiguous.
        _close(
            db,
            job,
            now,
            status=JobStatus.RECONCILING,
            outcome=AttemptOutcome.AMBIGUOUS,
            code=exc.code,
            message=exc.message,
        )
        job.available_at = now
    except Exception as exc:
        logger.exception("Unexpected error publishing job %s", job.id)
        _close(
            db,
            job,
            now,
            status=JobStatus.RECONCILING,
            outcome=AttemptOutcome.AMBIGUOUS,
            code="UNEXPECTED_ERROR",
            message=type(exc).__name__,
        )
        job.available_at = now


def _set_processing(db: Session, job: PublishingJob, now: datetime, exc: ProviderPending) -> None:
    """The platform is still processing an upload. Keep the container and poll again later."""
    job.provider_container_id = exc.container_id
    polls = db.scalar(
        select(func.count())
        .select_from(PublishingAttempt)
        .where(PublishingAttempt.job_id == job.id, PublishingAttempt.outcome == AttemptOutcome.PROCESSING)
    )
    if (polls or 0) >= MAX_PROCESSING_POLLS:
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.REJECTED,
            code="PROCESSING_TIMEOUT",
            message="The platform did not finish processing the media in time. Publish again to retry.",
        )
        return
    # A processing poll is not a failure, so it does not use up the retry budget.
    job.attempt_count = max(job.attempt_count - 1, 0)
    _close(db, job, now, status=JobStatus.RETRY_WAIT, outcome=AttemptOutcome.PROCESSING, code=exc.code)
    job.available_at = now + timedelta(seconds=PROCESSING_POLL_SECONDS)


def _reconcile(
    db: Session,
    job: PublishingJob,
    account: SocialAccount,
    connector: Connector,
    token: str,
    now: datetime,
) -> None:
    """Before any new publish, check whether the platform already holds this idempotency key."""
    try:
        found = connector.find_by_idempotency_key(token, account.provider_account_id, job.idempotency_key)
    except UnsupportedCapability:
        _close(
            db,
            job,
            now,
            status=JobStatus.NEEDS_REVIEW,
            outcome=AttemptOutcome.AMBIGUOUS,
            code="RECONCILE_UNSUPPORTED",
            message=(
                f"The result of an earlier {account.platform} publish is unknown and cannot be checked "
                "automatically. Confirm on the platform whether the post is live."
            ),
        )
        return
    except ProviderError as exc:
        _close(
            db,
            job,
            now,
            status=JobStatus.RECONCILING,
            outcome=AttemptOutcome.RECONCILE_ERROR,
            code=exc.code,
            message=exc.message,
        )
        job.available_at = now + timedelta(seconds=backoff_seconds(job.attempt_count))
        return

    if found is not None and found.provider_post_id:
        _mark_succeeded(db, job, now, found, AttemptOutcome.RECONCILED_FOUND)
        return

    # Confirmed absent. A publish may now be retried with the same idempotency key.
    if job.attempt_count >= job.max_attempts:
        _close(
            db,
            job,
            now,
            status=JobStatus.FAILED_PERMANENT,
            outcome=AttemptOutcome.RECONCILED_ABSENT,
            code="MAX_ATTEMPTS_EXCEEDED",
            message="Confirmed not published; retry budget exhausted.",
        )
        return
    _close(db, job, now, status=JobStatus.RETRY_WAIT, outcome=AttemptOutcome.RECONCILED_ABSENT, code=None)
    job.available_at = now


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
def run_once(
    db: Session,
    *,
    now: datetime | None = None,
    worker_id: str = "worker",
    max_jobs: int = 50,
) -> dict[str, int]:
    """One scheduler + publishing pass. Returns counts for logging and tests."""
    settings = get_settings()
    now = now or utcnow()
    promoted = promote_due_schedules(db, now)
    processed = 0
    for _ in range(max_jobs):
        job = _claim_one(db, now, worker_id, settings.worker_lease_seconds)
        if job is None:
            break
        process_job(db, job, now)
        processed += 1
    purged = purge_expired_oauth_states(db, now)
    return {"promoted": promoted, "processed": processed, "purged_states": purged}


def _notify_reconnect(db: Session, account: SocialAccount) -> None:
    """Tell workspace approvers that an account needs to be reconnected. Same transaction as the status change."""
    from app.services.notifications import notify_approvers

    notify_approvers(
        db,
        workspace_id=account.workspace_id,
        exclude_user_id=None,
        kind="account.action_required",
        title=f"{account.platform} account needs to be reconnected",
        entity_id=account.id,
        body="Publishing to this account is paused until it is reconnected.",
    )
