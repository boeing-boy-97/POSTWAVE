"""ORM models. Importing this package registers every table on Base.metadata (used by Alembic)."""

from app.models.analytics import MetricSnapshot
from app.models.audit import AuditLog
from app.models.content import ApprovalRequest, ContentPost, ContentVersion
from app.models.identity import User, Workspace, WorkspaceMember
from app.models.library import AIGeneration, BrandDocument, Campaign, Template
from app.models.media import MediaAsset
from app.models.notifications import Notification
from app.models.ops import WorkerHeartbeat
from app.models.publishing import PublishingAttempt, PublishingJob
from app.models.social import OAuthState, OAuthToken, SocialAccount

__all__ = [
    "AIGeneration",
    "ApprovalRequest",
    "AuditLog",
    "BrandDocument",
    "Campaign",
    "ContentPost",
    "ContentVersion",
    "MediaAsset",
    "MetricSnapshot",
    "Notification",
    "OAuthState",
    "OAuthToken",
    "PublishingAttempt",
    "PublishingJob",
    "SocialAccount",
    "Template",
    "User",
    "WorkerHeartbeat",
    "Workspace",
    "WorkspaceMember",
]
