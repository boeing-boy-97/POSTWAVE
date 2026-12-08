"""JSON API. Every workspace-scoped route checks membership and role in the service layer."""

from __future__ import annotations

import json

from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthDbSession, CurrentUser, DbSession
from app.core.errors import PlatformNotAvailable
from app.core.time import utcnow
from app.domain.enums import Platform
from app.models import (
    AuditLog,
    ContentPost,
    PublishingJob,
    SocialAccount,
    User,
    Workspace,
    WorkspaceMember,
)
from app.schemas import (
    AccountOut,
    ApproveIn,
    AttemptOut,
    AuditOut,
    AuthOut,
    ConnectOut,
    JobOut,
    MeOut,
    MetricSnapshotOut,
    NotificationOut,
    PostCreateIn,
    PostEditIn,
    PostOut,
    RejectIn,
    ResolveIn,
    ScheduleIn,
    SigninIn,
    SignupIn,
    UserOut,
    VersionOut,
    WorkspaceCreateIn,
    WorkspaceOut,
)
from app.security.tokens import create_access_token
from app.services import accounts as accounts_svc
from app.services import analytics as analytics_svc
from app.services import approvals, auth, content, publishing_jobs, scheduling
from app.services import notifications as notifications_svc
from app.services import usage as usage_svc
from app.services.workspaces import create_workspace, require_member

router = APIRouter(prefix="/api")


# --- auth ---------------------------------------------------------------------------------
@router.post("/auth/signup", response_model=AuthOut, status_code=201)
def signup(body: SignupIn, db: Session = AuthDbSession) -> AuthOut:
    workspace_name = (body.workspace_name or "").strip() or f"{body.name.strip()}'s workspace"
    user, workspace = auth.signup(
        db, email=body.email, password=body.password, name=body.name, workspace_name=workspace_name
    )
    return AuthOut(
        token=create_access_token(user.id),
        user=UserOut.model_validate(user),
        workspace=WorkspaceOut(id=workspace.id, name=workspace.name, role="owner"),
    )


@router.post("/auth/signin", response_model=AuthOut)
def signin(body: SigninIn, db: Session = AuthDbSession) -> AuthOut:
    user = auth.authenticate(db, email=body.email, password=body.password)
    return AuthOut(token=create_access_token(user.id), user=UserOut.model_validate(user))


@router.get("/auth/me", response_model=MeOut)
def me(user: User = CurrentUser) -> MeOut:
    return MeOut(user=UserOut.model_validate(user))


@router.post("/auth/forgot-password")
def forgot_password() -> None:
    # Reset links need an email provider (Gmail OAuth, Stage 3). Until then this fails explicitly
    # instead of issuing a token that cannot be delivered or verified.
    raise PlatformNotAvailable(
        "Password reset is not available yet. Contact your workspace owner.",
        code="PASSWORD_RESET_UNAVAILABLE",
    )


@router.post("/auth/reset-password")
def reset_password() -> None:
    raise PlatformNotAvailable(
        "Password reset is not available yet. Contact your workspace owner.",
        code="PASSWORD_RESET_UNAVAILABLE",
    )


# --- workspaces -----------------------------------------------------------------------------
@router.get("/workspaces", response_model=list[WorkspaceOut])
def list_workspaces(user: User = CurrentUser, db: Session = DbSession) -> list[WorkspaceOut]:
    rows = db.execute(
        select(Workspace, WorkspaceMember.role)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user.id)
        .order_by(Workspace.created_at)
    ).all()
    return [WorkspaceOut(id=w.id, name=w.name, role=role) for w, role in rows]


@router.post("/workspaces", response_model=WorkspaceOut, status_code=201)
def create_ws(body: WorkspaceCreateIn, user: User = CurrentUser, db: Session = DbSession) -> WorkspaceOut:
    ws = create_workspace(db, user_id=user.id, name=body.name.strip())
    db.commit()
    return WorkspaceOut(id=ws.id, name=ws.name, role="owner")


# --- social accounts ------------------------------------------------------------------------
def _account_out(a: SocialAccount) -> AccountOut:
    return AccountOut(
        id=a.id,
        platform=a.platform,
        provider_account_id=a.provider_account_id,
        display_name=a.display_name,
        handle=a.handle,
        account_type=a.account_type,
        status=a.status,
        connected_at=a.connected_at,
        disconnected_at=a.disconnected_at,
        last_error_code=a.last_error_code,
    )


@router.get("/workspaces/{workspace_id}/accounts", response_model=list[AccountOut])
def list_accounts(workspace_id: str, user: User = CurrentUser, db: Session = DbSession) -> list[AccountOut]:
    return [_account_out(a) for a in accounts_svc.list_accounts(db, user_id=user.id, workspace_id=workspace_id)]


@router.get("/platforms")
def list_platforms() -> dict[str, list[str]]:
    from app.integrations.registry import registered_platforms

    return {"all": list(Platform.ALL), "connectable": sorted(registered_platforms())}


@router.post("/workspaces/{workspace_id}/accounts/{platform}/connect", response_model=ConnectOut)
def connect(workspace_id: str, platform: str, user: User = CurrentUser, db: Session = DbSession) -> ConnectOut:
    url = accounts_svc.start_connection(db, user_id=user.id, workspace_id=workspace_id, platform=platform)
    return ConnectOut(authorization_url=url)


@router.post("/workspaces/{workspace_id}/accounts/{account_id}/disconnect", response_model=AccountOut)
def disconnect(workspace_id: str, account_id: str, user: User = CurrentUser, db: Session = DbSession) -> AccountOut:
    account = accounts_svc.disconnect_account(db, user_id=user.id, workspace_id=workspace_id, account_id=account_id)
    return _account_out(account)


# --- posts ----------------------------------------------------------------------------------
def _post_out(db: Session, post: ContentPost) -> PostOut:
    version = content.current_version(db, post)
    return PostOut(
        id=post.id,
        status=post.status,
        body=version.body,
        target_account_ids=json.loads(version.target_account_ids),
        media_url=version.media_url,
        media_type=version.media_type,
        platform_bodies=json.loads(version.platform_bodies) if version.platform_bodies else None,
        latest_version_number=post.latest_version_number,
        approved_version_number=post.approved_version_number,
        scheduled_at=post.scheduled_at,
        timezone=post.timezone,
        published_at=post.published_at,
        failure_summary=post.failure_summary,
        created_at=post.created_at,
        updated_at=post.updated_at,
    )


@router.get("/workspaces/{workspace_id}/posts", response_model=list[PostOut])
def list_posts(
    workspace_id: str,
    status: str | None = Query(default=None, max_length=32),
    user: User = CurrentUser,
    db: Session = DbSession,
) -> list[PostOut]:
    return [_post_out(db, p) for p in content.list_posts(db, user_id=user.id, workspace_id=workspace_id, status=status)]


@router.post("/workspaces/{workspace_id}/posts", response_model=PostOut, status_code=201)
def create_post(workspace_id: str, body: PostCreateIn, user: User = CurrentUser, db: Session = DbSession) -> PostOut:
    post = content.create_post(
        db,
        user_id=user.id,
        workspace_id=workspace_id,
        body=body.body,
        account_ids=body.account_ids,
        timezone=body.timezone,
        media_url=body.media_url,
        platform_bodies=body.platform_bodies,
    )
    return _post_out(db, post)


@router.get("/workspaces/{workspace_id}/posts/{post_id}", response_model=PostOut)
def get_post(workspace_id: str, post_id: str, user: User = CurrentUser, db: Session = DbSession) -> PostOut:
    return _post_out(db, content.get_post_for_reader(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id))


@router.put("/workspaces/{workspace_id}/posts/{post_id}", response_model=PostOut)
def edit_post(
    workspace_id: str, post_id: str, body: PostEditIn, user: User = CurrentUser, db: Session = DbSession
) -> PostOut:
    post = content.edit_post(
        db,
        user_id=user.id,
        workspace_id=workspace_id,
        post_id=post_id,
        body=body.body,
        account_ids=body.account_ids,
        media_url=body.media_url,
        platform_bodies=body.platform_bodies,
    )
    return _post_out(db, post)


@router.get("/workspaces/{workspace_id}/posts/{post_id}/versions", response_model=list[VersionOut])
def list_versions(
    workspace_id: str, post_id: str, user: User = CurrentUser, db: Session = DbSession
) -> list[VersionOut]:
    rows = content.list_versions(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id)
    return [
        VersionOut(
            version_number=v.version_number,
            body=v.body,
            target_account_ids=json.loads(v.target_account_ids),
            content_hash=v.content_hash,
            created_at=v.created_at,
        )
        for v in rows
    ]


@router.post("/workspaces/{workspace_id}/posts/{post_id}/submit", response_model=PostOut)
def submit(workspace_id: str, post_id: str, user: User = CurrentUser, db: Session = DbSession) -> PostOut:
    return _post_out(db, approvals.submit(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id))


@router.post("/workspaces/{workspace_id}/posts/{post_id}/withdraw", response_model=PostOut)
def withdraw(workspace_id: str, post_id: str, user: User = CurrentUser, db: Session = DbSession) -> PostOut:
    return _post_out(db, approvals.withdraw(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id))


@router.post("/workspaces/{workspace_id}/posts/{post_id}/approve", response_model=PostOut)
def approve(
    workspace_id: str, post_id: str, body: ApproveIn, user: User = CurrentUser, db: Session = DbSession
) -> PostOut:
    post = approvals.approve(
        db,
        user_id=user.id,
        workspace_id=workspace_id,
        post_id=post_id,
        version_number=body.version_number,
        comment=body.comment,
    )
    return _post_out(db, post)


@router.post("/workspaces/{workspace_id}/posts/{post_id}/reject", response_model=PostOut)
def reject(
    workspace_id: str, post_id: str, body: RejectIn, user: User = CurrentUser, db: Session = DbSession
) -> PostOut:
    return _post_out(
        db,
        approvals.reject(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id, comment=body.comment),
    )


@router.post("/workspaces/{workspace_id}/posts/{post_id}/schedule", response_model=PostOut)
def schedule(
    workspace_id: str, post_id: str, body: ScheduleIn, user: User = CurrentUser, db: Session = DbSession
) -> PostOut:
    scheduling.schedule(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id, scheduled_at=body.scheduled_at)
    return _post_out(db, content.get_post_for_reader(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id))


@router.post("/workspaces/{workspace_id}/posts/{post_id}/reschedule", response_model=PostOut)
def reschedule(
    workspace_id: str, post_id: str, body: ScheduleIn, user: User = CurrentUser, db: Session = DbSession
) -> PostOut:
    scheduling.reschedule(
        db, user_id=user.id, workspace_id=workspace_id, post_id=post_id, scheduled_at=body.scheduled_at
    )
    return _post_out(db, content.get_post_for_reader(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id))


@router.post("/workspaces/{workspace_id}/posts/{post_id}/publish-now", response_model=PostOut)
def publish_now(workspace_id: str, post_id: str, user: User = CurrentUser, db: Session = DbSession) -> PostOut:
    scheduling.publish_now(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id)
    return _post_out(db, content.get_post_for_reader(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id))


@router.post("/workspaces/{workspace_id}/posts/{post_id}/cancel", response_model=PostOut)
def cancel(workspace_id: str, post_id: str, user: User = CurrentUser, db: Session = DbSession) -> PostOut:
    scheduling.cancel(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id)
    return _post_out(db, content.get_post_for_reader(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id))


# --- publishing jobs ------------------------------------------------------------------------
def _job_out(j: PublishingJob) -> JobOut:
    return JobOut(
        id=j.id,
        post_id=j.post_id,
        social_account_id=j.social_account_id,
        version_number=j.version_number,
        status=j.status,
        attempt_count=j.attempt_count,
        max_attempts=j.max_attempts,
        available_at=j.available_at,
        provider_post_id=j.provider_post_id,
        provider_post_url=j.provider_post_url,
        last_error_code=j.last_error_code,
        last_error_message=j.last_error_message,
        published_at=j.published_at,
    )


@router.get("/workspaces/{workspace_id}/jobs", response_model=list[JobOut])
def list_jobs(
    workspace_id: str, post_id: str | None = None, user: User = CurrentUser, db: Session = DbSession
) -> list[JobOut]:
    return [
        _job_out(j) for j in publishing_jobs.list_jobs(db, user_id=user.id, workspace_id=workspace_id, post_id=post_id)
    ]


@router.get("/workspaces/{workspace_id}/jobs/{job_id}/attempts", response_model=list[AttemptOut])
def list_attempts(
    workspace_id: str, job_id: str, user: User = CurrentUser, db: Session = DbSession
) -> list[AttemptOut]:
    rows = publishing_jobs.list_attempts(db, user_id=user.id, workspace_id=workspace_id, job_id=job_id)
    return [
        AttemptOut(
            id=a.id,
            attempt_number=a.attempt_number,
            started_at=a.started_at,
            finished_at=a.finished_at,
            outcome=a.outcome,
            error_code=a.error_code,
            error_message=a.error_message,
        )
        for a in rows
    ]


@router.post("/workspaces/{workspace_id}/jobs/{job_id}/resolve", response_model=JobOut)
def resolve_job(
    workspace_id: str, job_id: str, body: ResolveIn, user: User = CurrentUser, db: Session = DbSession
) -> JobOut:
    job = publishing_jobs.resolve_review(
        db,
        user_id=user.id,
        workspace_id=workspace_id,
        job_id=job_id,
        outcome=body.outcome,
        provider_post_id=body.provider_post_id,
        provider_post_url=body.provider_post_url,
        now=utcnow(),
    )
    return _job_out(job)


# --- audit ----------------------------------------------------------------------------------
@router.get("/workspaces/{workspace_id}/audit", response_model=list[AuditOut])
def audit(workspace_id: str, user: User = CurrentUser, db: Session = DbSession) -> list[AuditOut]:
    require_member(db, user.id, workspace_id, ("owner", "admin"))
    rows = db.scalars(
        select(AuditLog).where(AuditLog.workspace_id == workspace_id).order_by(AuditLog.created_at.desc()).limit(200)
    )
    return [AuditOut.model_validate(r) for r in rows]


@router.post("/workspaces/{workspace_id}/accounts/{account_id}/metrics/collect", response_model=list[MetricSnapshotOut])
def collect_metrics(
    workspace_id: str, account_id: str, user: User = CurrentUser, db: Session = DbSession
) -> list[MetricSnapshotOut]:
    rows = analytics_svc.collect_account_metrics(db, user_id=user.id, workspace_id=workspace_id, account_id=account_id)
    return [MetricSnapshotOut.model_validate(r) for r in rows]


@router.get("/workspaces/{workspace_id}/analytics/snapshots", response_model=list[MetricSnapshotOut])
def list_metric_snapshots(
    workspace_id: str,
    account_id: str | None = Query(default=None, max_length=36),
    metric: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=200, ge=1, le=500),
    user: User = CurrentUser,
    db: Session = DbSession,
) -> list[MetricSnapshotOut]:
    rows = analytics_svc.list_snapshots(
        db, user_id=user.id, workspace_id=workspace_id, account_id=account_id, metric=metric, limit=limit
    )
    return [MetricSnapshotOut.model_validate(r) for r in rows]


@router.get("/workspaces/{workspace_id}/usage")
def get_usage(workspace_id: str, user: User = CurrentUser, db: Session = DbSession) -> dict[str, object]:
    return usage_svc.usage_view(db, user_id=user.id, workspace_id=workspace_id)


@router.get("/workspaces/{workspace_id}/analytics/status")
def get_analytics_status(
    workspace_id: str, user: User = CurrentUser, db: Session = DbSession
) -> list[dict[str, object]]:
    return analytics_svc.analytics_status(db, user_id=user.id, workspace_id=workspace_id)


@router.get("/workspaces/{workspace_id}/notifications", response_model=list[NotificationOut])
def list_notifications(
    workspace_id: str,
    unread: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=200),
    user: User = CurrentUser,
    db: Session = DbSession,
) -> list[NotificationOut]:
    rows = notifications_svc.list_for_user(
        db, user_id=user.id, workspace_id=workspace_id, unread_only=unread, limit=limit
    )
    return [NotificationOut.model_validate(r) for r in rows]


@router.post("/workspaces/{workspace_id}/notifications/{notification_id}/read", response_model=NotificationOut)
def read_notification(
    workspace_id: str, notification_id: str, user: User = CurrentUser, db: Session = DbSession
) -> NotificationOut:
    row = notifications_svc.mark_read(db, user_id=user.id, workspace_id=workspace_id, notification_id=notification_id)
    return NotificationOut.model_validate(row)
