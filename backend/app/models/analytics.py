"""Metric snapshots: append-only history of what a provider reported, and when.

Rules enforced by the schema:
- A value exists only when the provider returned it (AVAILABLE, with a value).
- An unreadable metric is stored as UNAVAILABLE with no value and a reason. It is never stored as 0.
- Rows are never updated. Each collection adds rows, so history is kept.
"""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.models.base import new_id


class MetricSnapshot(Base):
    __tablename__ = "metric_snapshots"
    __table_args__ = (
        CheckConstraint(
            "(availability = 'AVAILABLE' AND metric_value IS NOT NULL AND unavailable_reason IS NULL)"
            " OR (availability = 'UNAVAILABLE' AND metric_value IS NULL AND unavailable_reason IS NOT NULL)",
            name="ck_metric_snapshots_value_matches_availability",
        ),
        Index("ix_metric_snapshots_account_metric_time", "social_account_id", "metric_name", "collected_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    social_account_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("social_accounts.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_post_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    metric_name: Mapped[str] = mapped_column(String(64), nullable=False)
    metric_value: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    availability: Mapped[str] = mapped_column(String(16), nullable=False)
    unavailable_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_endpoint: Mapped[str] = mapped_column(String(255), nullable=False)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
