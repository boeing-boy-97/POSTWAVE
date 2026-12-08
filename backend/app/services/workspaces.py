"""Workspace membership and role enforcement. Every workspace-scoped query goes through here."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Forbidden, NotFound
from app.domain.enums import Role
from app.models import ContentPost, Workspace, WorkspaceMember
from app.models.base import new_id


def membership_for(db: Session, user_id: str, workspace_id: str) -> WorkspaceMember | None:
    return db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.workspace_id == workspace_id,
        )
    )


def require_member(
    db: Session,
    user_id: str,
    workspace_id: str,
    roles: Iterable[str] = Role.READERS,
) -> WorkspaceMember:
    """Non-members get NotFound, not Forbidden, so workspace ids cannot be probed."""
    membership = membership_for(db, user_id, workspace_id)
    if membership is None:
        raise NotFound("Workspace not found.")
    if membership.role not in frozenset(roles):
        raise Forbidden("Your role does not allow this action.", code="ROLE_NOT_ALLOWED")
    return membership


def create_workspace(db: Session, *, user_id: str, name: str) -> Workspace:
    workspace = Workspace(id=new_id(), name=name, created_by_id=user_id)
    db.add(workspace)
    db.flush()
    db.add(WorkspaceMember(id=new_id(), workspace_id=workspace.id, user_id=user_id, role=Role.OWNER))
    db.flush()
    return workspace


def get_post(db: Session, workspace_id: str, post_id: str) -> ContentPost:
    post = db.scalar(select(ContentPost).where(ContentPost.id == post_id, ContentPost.workspace_id == workspace_id))
    if post is None:
        raise NotFound("Post not found.")
    return post


def primary_workspace_id(db: Session, user_id: str) -> str:
    """The workspace a user's per-user library content is attached to: their oldest owned workspace.

    Used only where a library feature must create workspace content (campaign approval). Multi-
    workspace selection is part of the Stage 2 frontend integration.
    """
    row = db.scalar(
        select(WorkspaceMember.workspace_id)
        .where(WorkspaceMember.user_id == user_id, WorkspaceMember.role == Role.OWNER)
        .order_by(WorkspaceMember.created_at)
        .limit(1)
    )
    if row is None:
        row = db.scalar(
            select(WorkspaceMember.workspace_id)
            .where(WorkspaceMember.user_id == user_id)
            .order_by(WorkspaceMember.created_at)
            .limit(1)
        )
    if row is None:
        raise NotFound("No workspace is available for this account.")
    return row
