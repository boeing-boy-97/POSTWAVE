"""Notification foundation. Events call `notify_*` inside their own transaction.

Channels: only in-app delivery exists today. Gmail and Telegram delivery are not implemented, and
nothing in this module pretends otherwise. A notification row is the delivery record for in-app.
Duplicate unread notifications (same kind, same entity, same recipient) are not created again, so
a retried worker pass does not spam people.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import NotFound
from app.core.time import utcnow
from app.domain.enums import Role
from app.models import Notification, WorkspaceMember
from app.models.base import new_id
from app.services.workspaces import require_member

APPROVER_ROLES = tuple(Role.APPROVERS)


def notify(
    db: Session,
    *,
    workspace_id: str,
    recipient_ids: list[str],
    kind: str,
    title: str,
    body: str = "",
    entity_type: str,
    entity_id: str,
    now: datetime | None = None,
) -> list[Notification]:
    now = now or utcnow()
    created: list[Notification] = []
    for user_id in dict.fromkeys(recipient_ids):  # de-duplicate, keep order
        if not user_id:
            continue
        existing = db.scalar(
            select(Notification.id).where(
                Notification.user_id == user_id,
                Notification.kind == kind,
                Notification.entity_id == entity_id,
                Notification.read_at.is_(None),
            )
        )
        if existing:
            continue
        row = Notification(
            id=new_id(),
            workspace_id=workspace_id,
            user_id=user_id,
            kind=kind,
            title=title[:200],
            body=body[:1000],
            entity_type=entity_type,
            entity_id=entity_id,
            channel="in_app",
            created_at=now,
        )
        db.add(row)
        created.append(row)
    db.flush()
    return created


def approver_ids(db: Session, workspace_id: str) -> list[str]:
    return list(
        db.scalars(
            select(WorkspaceMember.user_id).where(
                WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.role.in_(APPROVER_ROLES)
            )
        )
    )


def notify_approvers(
    db: Session,
    *,
    workspace_id: str,
    exclude_user_id: str | None,
    kind: str,
    title: str,
    entity_id: str,
    body: str = "",
) -> list[Notification]:
    recipients = [u for u in approver_ids(db, workspace_id) if u != exclude_user_id]
    return notify(
        db,
        workspace_id=workspace_id,
        recipient_ids=recipients,
        kind=kind,
        title=title,
        body=body,
        entity_type="content_post",
        entity_id=entity_id,
    )


def list_for_user(
    db: Session, *, user_id: str, workspace_id: str, unread_only: bool = False, limit: int = 100
) -> list[Notification]:
    require_member(db, user_id, workspace_id, Role.ALL)
    stmt = select(Notification).where(Notification.workspace_id == workspace_id, Notification.user_id == user_id)
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    stmt = stmt.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(min(max(limit, 1), 200))
    return list(db.scalars(stmt))


def mark_read(
    db: Session, *, user_id: str, workspace_id: str, notification_id: str, now: datetime | None = None
) -> Notification:
    require_member(db, user_id, workspace_id, Role.ALL)
    row = db.scalar(
        select(Notification).where(
            Notification.id == notification_id,
            Notification.workspace_id == workspace_id,
            Notification.user_id == user_id,
        )
    )
    if row is None:
        raise NotFound("Notification not found.")
    if row.read_at is None:
        row.read_at = now or utcnow()
    db.commit()
    return row
