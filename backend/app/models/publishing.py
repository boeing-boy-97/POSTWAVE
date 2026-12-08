from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.domain.enums import AttemptOutcome, JobStatus
from app.models.base import TimestampMixin, new_id

_ATTEMPT_OUTCOMES: tuple[str, ...] = tuple(
    value for name, value in vars(AttemptOutcome).items() if name.isupper() and isinstance(value, str)
)


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ",".join(f"'{v}'" for v in values) + ")"


class PublishingJob(Base, TimestampMixin):
    """One publish of one approved version to one account.

    `idempotency_key` is unique. It is sent to the platform (where supported) and prevents two
    jobs for the same version and account from ever existing.
    """

    __tablename__ = "publishing_jobs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_publishing_jobs_idempotency_key"),
        CheckConstraint(_in_list("status", JobStatus.ALL), name="status_valid"),
        Index("ix_publishing_jobs_due", "status", "available_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    post_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("content_posts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    social_account_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("social_accounts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default=JobStatus.QUEUED)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    locked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Instagram media container. Created once and reused on retry, so one job never creates two containers.
    provider_container_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_post_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_post_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PublishingAttempt(Base):
    """Append-only log of every platform call (or reconciliation lookup)."""

    __tablename__ = "publishing_attempts"
    __table_args__ = (
        UniqueConstraint("job_id", "attempt_number", name="uq_publishing_attempts_job_number"),
        CheckConstraint(
            "outcome IS NULL OR " + _in_list("outcome", _ATTEMPT_OUTCOMES),
            name="outcome_valid",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publishing_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Sanitized platform response (never tokens). Truncated before storage.
    response_json: Mapped[str | None] = mapped_column(Text, nullable=True)
