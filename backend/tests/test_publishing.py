"""Publishing safety: idempotent jobs, reconcile-before-retry, PUBLISHED only on provider confirmation."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.errors import Conflict
from app.core.time import utcnow
from app.domain.enums import AccountStatus, AttemptOutcome, JobStatus, PostStatus
from app.integrations.base import (
    ProviderAmbiguous,
    ProviderAuthError,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTransient,
    PublishResult,
    TokenSet,
    UnsupportedCapability,
)
from app.integrations.registry import override_connectors
from app.models import (
    AuditLog,
    ContentPost,
    OAuthToken,
    PublishingAttempt,
    PublishingJob,
    SocialAccount,
    Workspace,
)
from app.models.base import new_id
from app.publishing import worker
from app.services import accounts, approvals, content, publishing_jobs, scheduling
from app.services.auth import signup
from tests.fakes import FakeConnector

T0 = utcnow().replace(microsecond=0)
SCHEDULE_AT = T0 + timedelta(hours=1)
AFTER = SCHEDULE_AT + timedelta(seconds=5)


def make_account(
    db, ws: Workspace, provider_account_id: str = "acct-1", owner_user_id: str | None = None
) -> SocialAccount:
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform="BLUESKY",
        provider_account_id=provider_account_id,
        display_name="Test Brand",
        handle="@brand",
        scopes="publish",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=owner_user_id or ws.created_by_id,
    )
    db.add(account)
    db.flush()
    accounts.store_tokens(
        db, account, TokenSet(access_token="access-1", refresh_token="refresh-1", expires_at=None), utcnow()
    )
    db.commit()
    return account


def make_post(db, user, ws: Workspace, account: SocialAccount, body: str = "Hello world") -> ContentPost:
    post = content.create_post(
        db, user_id=user.id, workspace_id=ws.id, body=body, account_ids=[account.id], timezone="UTC"
    )
    approvals.submit(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
    approvals.approve(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, version_number=1, comment=None)
    return post


@pytest.fixture()
def setup(db):
    user, ws = signup(db, email="pub@example.com", password="long-enough-pw", name="Pub", workspace_name="Pub WS")
    db.commit()
    account = make_account(db, ws)
    return user, ws, account


def _schedule(db, user, ws, post, when=SCHEDULE_AT):
    return scheduling.schedule(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, scheduled_at=when, now=T0)


def _job(db, post) -> PublishingJob:
    db.expire_all()
    return db.scalars(select(PublishingJob).where(PublishingJob.post_id == post.id)).one()


def _post(db, post) -> ContentPost:
    db.expire_all()
    return db.get(ContentPost, post.id)


def _run(db, now, max_jobs=50):
    return worker.run_once(db, now=now, worker_id="test-worker", max_jobs=max_jobs)


# --- happy path and provider confirmation ----------------------------------------------------
def test_scheduled_post_publishes_only_after_provider_confirms(db, setup):
    user, ws, account = setup
    fake = FakeConnector()
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        assert _post(db, post).status == PostStatus.SCHEDULED
        _run(db, now=SCHEDULE_AT - timedelta(seconds=1))
        assert _post(db, post).status == PostStatus.SCHEDULED  # not due yet
        assert fake.publish_calls == []
        _run(db, now=AFTER)

    job = _job(db, post)
    assert job.status == JobStatus.SUCCEEDED
    assert job.provider_post_id == "post-1"
    assert _post(db, post).status == PostStatus.PUBLISHED
    assert _post(db, post).published_at is not None
    assert len(fake.publish_calls) == 1
    assert fake.publish_calls[0].idempotency_key == job.idempotency_key


def test_provider_raw_response_is_sanitized_before_storage(db, setup):
    user, ws, account = setup
    with override_connectors(FakeConnector()):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)
    attempt = db.scalars(select(PublishingAttempt)).one()
    stored = json.loads(attempt.response_json)
    assert "access_token" not in stored
    assert stored["ok"] is True


def test_success_without_provider_id_never_marks_published(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=["no_id"])
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER, max_jobs=1)
    assert _job(db, post).status == JobStatus.RECONCILING
    assert _post(db, post).status == PostStatus.PUBLISHING


# --- ambiguous outcomes: reconcile before any retry -------------------------------------------
def test_timeout_is_reconciled_and_not_republished_when_post_exists(db, setup):
    user, ws, account = setup
    fake = FakeConnector(
        publish_behaviour=[ProviderAmbiguous("request timed out")],
        lookup_result=PublishResult(provider_post_id="found-1", provider_post_url="https://p/1"),
    )
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER, max_jobs=1)
        assert _job(db, post).status == JobStatus.RECONCILING
        _run(db, now=AFTER, max_jobs=1)

    job = _job(db, post)
    assert job.status == JobStatus.SUCCEEDED
    assert job.provider_post_id == "found-1"
    assert _post(db, post).status == PostStatus.PUBLISHED
    assert len(fake.publish_calls) == 1, "a timed-out publish must not be sent again when the post exists"
    assert fake.lookup_calls == 1


def test_reconcile_absent_allows_retry_with_same_idempotency_key(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderAmbiguous("timeout")], lookup_result=None)
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER, max_jobs=1)  # ambiguous -> RECONCILING
        _run(db, now=AFTER, max_jobs=1)  # lookup says absent -> RETRY_WAIT
        assert _post(db, post).status == PostStatus.PUBLISHING
        assert len(fake.publish_calls) == 1
        _run(db, now=AFTER, max_jobs=1)  # publish again

    job = _job(db, post)
    assert job.status == JobStatus.SUCCEEDED
    assert len(fake.publish_calls) == 2
    assert fake.publish_calls[0].idempotency_key == fake.publish_calls[1].idempotency_key
    outcomes = [a.outcome for a in db.scalars(select(PublishingAttempt).order_by(PublishingAttempt.attempt_number))]
    assert AttemptOutcome.RECONCILED_ABSENT in outcomes


def test_unsupported_lookup_moves_job_to_manual_review_not_retry(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderAmbiguous("timeout")], lookup_supported=False)
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)  # ambiguous, then reconcile is unsupported
    assert _job(db, post).status == JobStatus.NEEDS_REVIEW
    assert _post(db, post).status == PostStatus.PUBLISHING
    assert len(fake.publish_calls) == 1


def test_needs_review_blocks_automatic_and_manual_republish(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderAmbiguous("timeout")], lookup_supported=False)
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)
        with pytest.raises(Conflict) as info:
            scheduling.publish_now(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
    assert info.value.code in ("NOT_PUBLISHABLE", "REVIEW_REQUIRED")
    assert len(fake.publish_calls) == 1


def test_manual_resolution_published_requires_provider_id(db, setup):
    from app.core.errors import Unprocessable

    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderAmbiguous("timeout")], lookup_supported=False)
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)
        job = _job(db, post)
        with pytest.raises(Unprocessable):
            publishing_jobs.resolve_review(
                db,
                user_id=user.id,
                workspace_id=ws.id,
                job_id=job.id,
                outcome="PUBLISHED",
                provider_post_id=None,
                provider_post_url=None,
                now=utcnow(),
            )
        publishing_jobs.resolve_review(
            db,
            user_id=user.id,
            workspace_id=ws.id,
            job_id=job.id,
            outcome="PUBLISHED",
            provider_post_id="confirmed-9",
            provider_post_url=None,
            now=utcnow(),
        )
    assert _job(db, post).status == JobStatus.SUCCEEDED
    assert _post(db, post).status == PostStatus.PUBLISHED


def test_manual_resolution_not_published_marks_post_failed_and_allows_retry(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderAmbiguous("timeout")], lookup_supported=False)
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)
        publishing_jobs.resolve_review(
            db,
            user_id=user.id,
            workspace_id=ws.id,
            job_id=_job(db, post).id,
            outcome="NOT_PUBLISHED",
            provider_post_id=None,
            provider_post_url=None,
            now=utcnow(),
        )
        assert _post(db, post).status == PostStatus.FAILED
        scheduling.publish_now(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
        _run(db, now=utcnow())
    assert _post(db, post).status == PostStatus.PUBLISHED
    assert len(fake.publish_calls) == 2


def test_lease_expiry_mid_publish_reconciles_before_publishing(db, setup):
    user, ws, account = setup
    fake = FakeConnector(lookup_result=None)
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER, max_jobs=0)  # promote only
        job = _job(db, post)
        job.status = JobStatus.IN_PROGRESS
        job.attempt_count = 1
        job.locked_by = "crashed-worker"
        job.locked_until = AFTER - timedelta(minutes=10)
        db.commit()
        _run(db, now=AFTER, max_jobs=1)  # expired lease -> RECONCILING -> lookup -> RETRY_WAIT
        assert fake.publish_calls == []
        _run(db, now=AFTER, max_jobs=1)
    assert fake.lookup_calls == 1
    assert len(fake.publish_calls) == 1
    assert _job(db, post).status == JobStatus.SUCCEEDED


# --- failures and retries -----------------------------------------------------------------------
def test_transient_error_backs_off_then_succeeds(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderTransient("503 from provider")])
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER, max_jobs=1)
        job = _job(db, post)
        assert job.status == JobStatus.RETRY_WAIT
        assert job.available_at > AFTER
        assert _run(db, now=AFTER)["processed"] == 0
        _run(db, now=job.available_at + timedelta(seconds=1))
    assert _job(db, post).status == JobStatus.SUCCEEDED
    assert _post(db, post).status == PostStatus.PUBLISHED


def test_rate_limit_honours_retry_after(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderRateLimited("slow down", retry_after=900)])
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER, max_jobs=1)
    job = _job(db, post)
    assert job.status == JobStatus.RETRY_WAIT
    assert job.available_at >= AFTER + timedelta(seconds=900)


def test_retry_budget_exhaustion_fails_post_with_summary(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderTransient("down")] * 5)
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        job = _job(db, post)
        job.max_attempts = 2
        db.commit()
        now = utcnow() + timedelta(days=2)
        for _ in range(3):
            _run(db, now=now, max_jobs=1)
            # Advance past the backoff so the next attempt is due.
            now = max(now, _job(db, post).available_at) + timedelta(seconds=1)
    assert _job(db, post).status == JobStatus.FAILED_PERMANENT
    assert _post(db, post).status == PostStatus.FAILED
    assert "Retry budget exhausted" in _job(db, post).last_error_message


def test_rejected_content_fails_without_retry(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderRejected("text too long")])
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)
    assert _job(db, post).status == JobStatus.FAILED_PERMANENT
    assert _post(db, post).status == PostStatus.FAILED
    assert len(fake.publish_calls) == 1


def test_auth_error_marks_account_for_reconnect(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[ProviderAuthError("token revoked")])
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)
    db.expire_all()
    assert db.get(SocialAccount, account.id).status == AccountStatus.ACTION_REQUIRED
    assert _job(db, post).status == JobStatus.FAILED_PERMANENT


def test_expired_token_is_refreshed_before_publish(db, setup):
    from datetime import datetime

    user, ws, account = setup
    row = db.scalars(select(OAuthToken).where(OAuthToken.social_account_id == account.id)).one()
    row.access_expires_at = datetime(2000, 1, 1, tzinfo=AFTER.tzinfo)
    db.commit()
    fake = FakeConnector()
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)
    assert _post(db, post).status == PostStatus.PUBLISHED
    assert fake.publish_calls, "publish should run with the refreshed token"


def test_unexpected_exception_is_treated_as_ambiguous(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[RuntimeError("socket reset")], lookup_result=None)
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER, max_jobs=1)
    assert _job(db, post).status == JobStatus.RECONCILING
    assert _post(db, post).status == PostStatus.PUBLISHING


def test_platform_without_publish_support_fails_explicitly(db, setup):
    user, ws, account = setup
    fake = FakeConnector(publish_behaviour=[UnsupportedCapability("no publish API")])
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)
    assert _job(db, post).last_error_code == "PLATFORM_NOT_AVAILABLE"
    assert _post(db, post).status == PostStatus.FAILED


def test_unregistered_platform_fails_explicitly(db, setup):
    user, ws, account = setup
    with override_connectors():
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        _run(db, now=AFTER)
    assert _job(db, post).last_error_code == "PLATFORM_NOT_AVAILABLE"
    assert _post(db, post).status == PostStatus.FAILED


# --- approval, edits and cancellation ----------------------------------------------------------
def test_editing_after_scheduling_stops_the_queued_publish(db, setup):
    user, ws, account = setup
    fake = FakeConnector()
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        content.edit_post(
            db, user_id=user.id, workspace_id=ws.id, post_id=post.id, body="Changed text", account_ids=[account.id]
        )
        _run(db, now=AFTER)
    assert fake.publish_calls == []
    assert _post(db, post).status == PostStatus.DRAFT
    assert _job(db, post).status == JobStatus.CANCELLED


def test_cancel_scheduled_post_prevents_publish(db, setup):
    user, ws, account = setup
    fake = FakeConnector()
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        scheduling.cancel(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
        _run(db, now=AFTER)
    assert fake.publish_calls == []
    assert _post(db, post).status == PostStatus.CANCELLED


def test_edit_invalidates_approval(db, setup):
    user, ws, account = setup
    post = make_post(db, user, ws, account)
    assert _post(db, post).approved_version_number == 1
    content.edit_post(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, body="v2", account_ids=[account.id])
    fresh = _post(db, post)
    assert fresh.status == PostStatus.DRAFT
    assert fresh.approved_version_number is None
    assert fresh.latest_version_number == 2


def test_approval_of_stale_version_is_refused(db, setup):
    user, ws, account = setup
    post = make_post(db, user, ws, account)
    content.edit_post(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, body="v2", account_ids=[account.id])
    approvals.submit(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
    with pytest.raises(Conflict) as info:
        approvals.approve(db, user_id=user.id, workspace_id=ws.id, post_id=post.id, version_number=1, comment=None)
    assert info.value.code == "STALE_VERSION"


def test_cannot_schedule_unapproved_draft(db, setup):
    user, ws, account = setup
    post = content.create_post(
        db, user_id=user.id, workspace_id=ws.id, body="draft", account_ids=[account.id], timezone="UTC"
    )
    with pytest.raises(Conflict) as info:
        _schedule(db, user, ws, post)
    assert info.value.code == "NOT_APPROVED"


def test_schedule_in_past_is_refused(db, setup):
    from app.core.errors import Unprocessable

    user, ws, account = setup
    post = make_post(db, user, ws, account)
    with pytest.raises(Unprocessable) as info:
        _schedule(db, user, ws, post, when=T0 - timedelta(minutes=5))
    assert info.value.code == "SCHEDULE_IN_PAST"


def test_reschedule_moves_the_same_job(db, setup):
    user, ws, account = setup
    with override_connectors(FakeConnector()):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        scheduling.reschedule(
            db,
            user_id=user.id,
            workspace_id=ws.id,
            post_id=post.id,
            scheduled_at=SCHEDULE_AT + timedelta(hours=2),
            now=T0,
        )
    jobs = db.scalars(select(PublishingJob).where(PublishingJob.post_id == post.id)).all()
    assert len(jobs) == 1
    assert jobs[0].status == JobStatus.QUEUED
    assert jobs[0].available_at == SCHEDULE_AT + timedelta(hours=2)


def test_disconnect_cancels_queued_jobs_and_nothing_publishes(db, setup):
    user, ws, account = setup
    fake = FakeConnector()
    with override_connectors(fake):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        accounts.disconnect_account(db, user_id=user.id, workspace_id=ws.id, account_id=account.id)
        _run(db, now=AFTER)
    assert fake.publish_calls == []
    assert _job(db, post).status == JobStatus.CANCELLED


# --- idempotent enqueue and database guarantees -------------------------------------------------
def test_enqueue_is_idempotent_per_post_version_account(db, setup):
    user, ws, account = setup
    post = make_post(db, user, ws, account)
    version = content.current_version(db, post)
    for _ in range(3):
        publishing_jobs.ensure_jobs_for_version(
            db, actor_user_id=user.id, post=post, version=version, available_at=utcnow(), max_attempts=5
        )
    db.commit()
    assert len(db.scalars(select(PublishingJob).where(PublishingJob.post_id == post.id)).all()) == 1


def test_database_rejects_duplicate_idempotency_key(db, setup):
    user, ws, account = setup
    post = make_post(db, user, ws, account)
    version = content.current_version(db, post)
    publishing_jobs.ensure_jobs_for_version(
        db, actor_user_id=user.id, post=post, version=version, available_at=utcnow(), max_attempts=5
    )
    db.commit()
    existing = _job(db, post)
    duplicate = PublishingJob(
        id=new_id(),
        workspace_id=ws.id,
        post_id=post.id,
        social_account_id=account.id,
        version_number=1,
        idempotency_key=existing.idempotency_key,
        status=JobStatus.QUEUED,
        available_at=utcnow(),
        attempt_count=0,
        max_attempts=5,
    )
    db.add(duplicate)
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


def test_two_workers_never_claim_the_same_job(db, setup):
    from app.database.session import session_factory, set_rls_system

    user, ws, account = setup
    post = make_post(db, user, ws, account)
    _schedule(db, user, ws, post)
    _run(db, now=AFTER, max_jobs=0)
    other = session_factory()()
    set_rls_system(other)  # a second worker is a trusted system process
    try:
        # Worker A holds the row lock (uncommitted), so worker B must skip it.
        db.scalars(select(PublishingJob).with_for_update()).all()
        assert worker._claim_one(other, AFTER, "B", 300) is None
    finally:
        db.rollback()
        other.close()


def test_scheduler_only_promotes_due_posts(db, setup):
    user, ws, account = setup
    with override_connectors(FakeConnector()):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
        assert worker.promote_due_schedules(db, SCHEDULE_AT - timedelta(seconds=1)) == 0
        assert worker.promote_due_schedules(db, AFTER) == 1
    assert _post(db, post).status == PostStatus.PUBLISHING


def test_publish_now_from_draft_is_refused(db, setup):
    user, ws, account = setup
    post = content.create_post(
        db, user_id=user.id, workspace_id=ws.id, body="draft", account_ids=[account.id], timezone="UTC"
    )
    with pytest.raises(Conflict) as info:
        scheduling.publish_now(db, user_id=user.id, workspace_id=ws.id, post_id=post.id)
    assert info.value.code == "NOT_PUBLISHABLE"


def test_audit_metadata_strips_secret_keys(db, setup):
    from app.services.audit import record

    user, ws, _account = setup
    record(
        db,
        workspace_id=ws.id,
        actor_user_id=user.id,
        action="test.event",
        entity_type="x",
        entity_id="1",
        metadata={"access_token": "t", "client_secret": "s", "code_verifier": "v", "safe": 1},
    )
    db.commit()
    row = db.scalars(select(AuditLog).where(AuditLog.action == "test.event")).one()
    stored = json.loads(row.metadata_json)
    assert stored == {"safe": 1}


# --- user-facing failure summary --------------------------------------------------------------
def test_failure_summary_is_plain_language_without_ids_or_internal_codes(db, setup):
    """The summary is shown in the UI, so it must not contain account IDs or raw job status codes."""
    from app.publishing.finalize import finalize_post

    user, ws, account = setup
    with override_connectors(FakeConnector()):
        post = make_post(db, user, ws, account)
        _schedule(db, user, ws, post)
    job = _job(db, post)
    job.status = JobStatus.FAILED_PERMANENT
    job.last_error_code = ProviderAuthError.code
    job.last_error_message = "raw provider text that must stay internal"
    db.commit()
    post_row = _post(db, post)
    post_row.status = PostStatus.PUBLISHING
    db.commit()

    finalize_post(db, post_row, T0)
    db.commit()

    summary = _post(db, post).failure_summary
    assert summary is not None
    assert account.id not in summary
    assert "FAILED_PERMANENT" not in summary
    assert ProviderAuthError.code not in summary
    assert "raw provider text" not in summary
    assert "Reconnect" in summary
    assert summary.startswith("Bluesky:")
