"""Canonical status and role values. Database CHECK constraints are generated from these."""

from __future__ import annotations


class Role:
    OWNER = "owner"
    ADMIN = "admin"
    EDITOR = "editor"
    VIEWER = "viewer"

    ALL = (OWNER, ADMIN, EDITOR, VIEWER)
    # Approving, scheduling and publishing. Only the account owner may publish through their account.
    APPROVERS = frozenset({OWNER, ADMIN})
    # Creating and editing drafts, and connecting or disconnecting accounts the caller owns.
    WRITERS = frozenset({OWNER, ADMIN, EDITOR})
    READERS = frozenset(ALL)


class Platform:
    INSTAGRAM = "INSTAGRAM"
    FACEBOOK = "FACEBOOK"
    LINKEDIN = "LINKEDIN"
    YOUTUBE = "YOUTUBE"
    TIKTOK = "TIKTOK"
    X = "X"
    BLUESKY = "BLUESKY"
    MASTODON = "MASTODON"
    PINTEREST = "PINTEREST"
    THREADS = "THREADS"

    ALL = (INSTAGRAM, FACEBOOK, LINKEDIN, YOUTUBE, TIKTOK, X, BLUESKY, MASTODON, PINTEREST, THREADS)


class AccountStatus:
    CONNECTED = "CONNECTED"
    ACTION_REQUIRED = "ACTION_REQUIRED"
    DISCONNECTED = "DISCONNECTED"

    ALL = (CONNECTED, ACTION_REQUIRED, DISCONNECTED)


class PostStatus:
    DRAFT = "DRAFT"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    REJECTED = "REJECTED"
    APPROVED = "APPROVED"
    SCHEDULED = "SCHEDULED"
    PUBLISHING = "PUBLISHING"
    PUBLISHED = "PUBLISHED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    ALL = (
        DRAFT,
        PENDING_APPROVAL,
        REJECTED,
        APPROVED,
        SCHEDULED,
        PUBLISHING,
        PUBLISHED,
        FAILED,
        CANCELLED,
    )


class ApprovalDecision:
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"

    ALL = (PENDING, APPROVED, REJECTED, SUPERSEDED)


class JobStatus:
    QUEUED = "QUEUED"
    IN_PROGRESS = "IN_PROGRESS"
    RETRY_WAIT = "RETRY_WAIT"
    # Outcome unknown (timeout, lost lease). Must be reconciled before any new publish call.
    RECONCILING = "RECONCILING"
    SUCCEEDED = "SUCCEEDED"
    FAILED_PERMANENT = "FAILED_PERMANENT"
    # Outcome cannot be determined automatically. A human must confirm on the platform.
    NEEDS_REVIEW = "NEEDS_REVIEW"
    CANCELLED = "CANCELLED"

    ALL = (
        QUEUED,
        IN_PROGRESS,
        RETRY_WAIT,
        RECONCILING,
        SUCCEEDED,
        FAILED_PERMANENT,
        NEEDS_REVIEW,
        CANCELLED,
    )

    # Jobs that still need work. A post cannot finish while any of these exist.
    ACTIVE = frozenset({QUEUED, IN_PROGRESS, RETRY_WAIT, RECONCILING})
    # Jobs that may be (re)queued by a user publish action.
    REQUEUEABLE = frozenset({FAILED_PERMANENT, CANCELLED})


class AttemptOutcome:
    SUCCESS = "SUCCESS"
    TRANSIENT_ERROR = "TRANSIENT_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    AUTH_ERROR = "AUTH_ERROR"
    REJECTED = "REJECTED"
    AMBIGUOUS = "AMBIGUOUS"
    RECONCILED_FOUND = "RECONCILED_FOUND"
    RECONCILED_ABSENT = "RECONCILED_ABSENT"
    RECONCILE_ERROR = "RECONCILE_ERROR"
    CANCELLED = "CANCELLED"
    MANUALLY_RESOLVED = "MANUALLY_RESOLVED"
    # The platform accepted the upload but is still processing it. Not a failure; polled again later.
    PROCESSING = "PROCESSING"
