"""Workspace isolation: a user never sees or changes another workspace's data.

Non-members receive NotFound (not Forbidden), so workspace and post ids cannot be probed.
"""

from __future__ import annotations

import pytest

from app.core.errors import Forbidden, NotFound
from app.domain.enums import Role
from app.models import User, WorkspaceMember
from app.models.base import new_id
from app.security.passwords import hash_password
from app.services import content
from app.services.auth import signup
from app.services.workspaces import require_member


def _user(db, email: str):
    user, ws = signup(db, email=email, password="long-enough-pw", name=email, workspace_name=f"{email} ws")
    db.commit()
    return user, ws


def _member(db, ws, email: str, role: str) -> User:
    user = User(id=new_id(), email=email, password_hash=hash_password("long-enough-pw"), name=email)
    db.add(user)
    db.flush()
    db.add(WorkspaceMember(id=new_id(), workspace_id=ws.id, user_id=user.id, role=role))
    db.commit()
    return user


def test_outsider_gets_not_found_for_workspace_and_posts(db):
    _alice, ws_a = _user(db, "alice@example.com")
    bob, _ws_b = _user(db, "bob@example.com")
    with pytest.raises(NotFound):
        require_member(db, bob.id, ws_a.id)
    with pytest.raises(NotFound):
        content.list_posts(db, user_id=bob.id, workspace_id=ws_a.id)


def test_post_from_other_workspace_is_not_found(db):
    from tests.test_publishing import make_account, make_post

    alice, ws_a = _user(db, "alice2@example.com")
    bob, ws_b = _user(db, "bob2@example.com")
    account = make_account(db, ws_a)
    post = make_post(db, alice, ws_a, account)
    with pytest.raises(NotFound):
        content.get_post_for_reader(db, user_id=bob.id, workspace_id=ws_b.id, post_id=post.id)
    with pytest.raises(NotFound):
        content.edit_post(db, user_id=bob.id, workspace_id=ws_b.id, post_id=post.id, body="x", account_ids=[account.id])


def test_account_from_other_workspace_cannot_be_targeted(db):
    from tests.test_publishing import make_account

    _alice, ws_a = _user(db, "alice3@example.com")
    bob, ws_b = _user(db, "bob3@example.com")
    foreign_account = make_account(db, ws_a)
    with pytest.raises(Exception) as info:
        content.create_post(
            db, user_id=bob.id, workspace_id=ws_b.id, body="hi", account_ids=[foreign_account.id], timezone="UTC"
        )
    assert getattr(info.value, "code", "") == "ACCOUNT_NOT_FOUND"


def test_viewer_cannot_create_or_approve(db):
    _owner, ws = _user(db, "owner4@example.com")
    viewer = _member(db, ws, "viewer4@example.com", Role.VIEWER)
    from tests.test_publishing import make_account

    account = make_account(db, ws)
    with pytest.raises(Forbidden):
        content.create_post(
            db, user_id=viewer.id, workspace_id=ws.id, body="hi", account_ids=[account.id], timezone="UTC"
        )


def test_editor_can_draft_but_not_approve_or_schedule(db):
    from datetime import timedelta

    from app.core.time import utcnow
    from app.services import approvals, scheduling
    from tests.test_publishing import make_account

    _owner, ws = _user(db, "owner5@example.com")
    editor = _member(db, ws, "editor5@example.com", Role.EDITOR)
    account = make_account(db, ws, owner_user_id=editor.id)
    post = content.create_post(
        db, user_id=editor.id, workspace_id=ws.id, body="draft", account_ids=[account.id], timezone="UTC"
    )
    approvals.submit(db, user_id=editor.id, workspace_id=ws.id, post_id=post.id)
    with pytest.raises(Forbidden):
        approvals.approve(db, user_id=editor.id, workspace_id=ws.id, post_id=post.id, version_number=1, comment=None)
    with pytest.raises(Forbidden):
        scheduling.schedule(
            db, user_id=editor.id, workspace_id=ws.id, post_id=post.id, scheduled_at=utcnow() + timedelta(hours=1)
        )


def test_audit_log_is_owner_admin_only(db):
    owner, ws = _user(db, "owner6@example.com")
    editor = _member(db, ws, "editor6@example.com", Role.EDITOR)
    with pytest.raises(Forbidden):
        require_member(db, editor.id, ws.id, ("owner", "admin"))
    require_member(db, owner.id, ws.id, ("owner", "admin"))
