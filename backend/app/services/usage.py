"""Usage counts and enforcement against the owner-configured limits.

Counting rules (documented in docs/USAGE_LIMITS.md):
- posts_per_month: posts created in the workspace this calendar month (UTC), including drafts.
- connected_accounts: accounts in the workspace that are not disconnected right now.
- uploads_per_month: library files uploaded to the workspace this calendar month (UTC), including deleted ones,
  because deletion does not free the quota in this version.

When a limit is not configured, nothing is refused and the usage view reports it as null.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.time import utcnow
from app.domain.enums import AccountStatus, Role
from app.domain.usage import (
    ALLOWED_METRICS,
    CONNECTED_ACCOUNTS,
    MONTHLY_METRICS,
    POSTS_PER_MONTH,
    UPLOADS_PER_MONTH,
    month_start,
    parse_usage_limits,
)
from app.models import ContentPost, SocialAccount
from app.models.media import MediaAsset
from app.services.workspaces import require_member


class UsageLimitReached(AppError):
    status_code = 402
    code = "USAGE_LIMIT_REACHED"


def configured_limits() -> dict[str, int]:
    return parse_usage_limits(get_settings().usage_limits)


def _used(db: Session, workspace_id: str, metric: str, since: datetime) -> int:
    if metric == POSTS_PER_MONTH:
        stmt = (
            select(func.count())
            .select_from(ContentPost)
            .where(ContentPost.workspace_id == workspace_id, ContentPost.created_at >= since)
        )
    elif metric == UPLOADS_PER_MONTH:
        stmt = (
            select(func.count())
            .select_from(MediaAsset)
            .where(MediaAsset.workspace_id == workspace_id, MediaAsset.created_at >= since)
        )
    elif metric == CONNECTED_ACCOUNTS:
        stmt = (
            select(func.count())
            .select_from(SocialAccount)
            .where(SocialAccount.workspace_id == workspace_id, SocialAccount.status != AccountStatus.DISCONNECTED)
        )
    else:  # pragma: no cover - guarded by ALLOWED_METRICS
        raise ValueError(metric)
    return int(db.scalar(stmt) or 0)


def usage_view(db: Session, *, user_id: str, workspace_id: str, now: datetime | None = None) -> dict[str, object]:
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.ALL)
    limits = configured_limits()
    since = month_start(now)
    metrics = []
    for metric in ALLOWED_METRICS:
        metrics.append(
            {
                "metric": metric,
                "period": "month" if metric in MONTHLY_METRICS else "current",
                "used": _used(db, workspace_id, metric, since),
                "limit": limits.get(metric),  # None means not configured
            }
        )
    return {"configured": bool(limits), "period_start": since.isoformat(), "metrics": metrics}


def enforce(db: Session, *, workspace_id: str, metric: str, now: datetime | None = None) -> None:
    """Refuse the action when the configured limit is already reached. Does nothing when no limit is set."""
    limit = configured_limits().get(metric)
    if limit is None:
        return
    used = _used(db, workspace_id, metric, month_start(now or utcnow()))
    if used >= limit:
        raise UsageLimitReached(
            "This workspace has reached its plan limit for this period. Ask the platform owner to raise it.",
            details={"metric": metric, "limit": limit, "used": used},
        )
