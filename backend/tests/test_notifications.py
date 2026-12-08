"""Notifications are created by backend events, in the same transaction, and only the recipient can read them."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.errors import NotFound
from app.domain.enums import PostStatus
from app.integrations.base import ProviderRejected
from app.integrations.registry import override_connectors
from app.models import Notification, User, WorkspaceMember
from app.models.base import new_id
from app.publishing import worker
from app.services import approvals, content
from app.services.auth import signup
from app.services.notifications import list_for_user, mark_read, notify
from tests.fakes import FakeConnector
from tests.test_publishing import AFTER, _post, _run, _schedule, make_account, make_post


@pytest.fixture()
def team(db):
    owner, ws = signup(db, email="own@example.com", password="long-enough-pw", name="Owner", workspace_name="Team")
    db.commit()
    editor = _member(db, ws, "editor@example.com", "editor")
    admin = _member(db, ws, "admin@example.com", "admin")
    viewer = _member(db, ws, "viewer@example.com", "viewer")
    account = make_account(db, ws)
    # The editor drafts against an account they connected themselves. Members cannot target each other's accounts.
    editor_account = make_account(db, ws, provider_account_id="acct-editor", owner_user_id=editor.id)
    return {
        "owner": owner,
        "ws": ws,
        "editor": editor,
        "admin": admin,
        "viewer": viewer,
        "account": account,
        "editor_account": editor_account,
    }


def _member(db, ws, email, role):
    user = User(id=new_id(), email=email, password_hash="x", name=role.title())
    db.add(user)
    db.flush()
    db.add(WorkspaceMember(id=new_id(), workspace_id=ws.id, user_id=user.id, role=role))
    db.commit()
    return user


def _kinds(db, user, ws):
    return sorted(n.kind for n in db.scalars(select(Notification).where(Notification.user_id == user.id)))


def test_submit_notifies_approvers_but_not_the_submitter(db, team):
    ws, editor, owner, admin = team["ws"], team["editor"], team["owner"], team["admin"]
    post = content.create_post(
        db, user_id=editor.id, workspace_id=ws.id, body="Draft", account_ids=[team["editor_account"].id], timezone="UTC"
    )
    approvals.submit(db, user_id=editor.id, workspace_id=ws.id, post_id=post.id)
    assert _kinds(db, owner, ws) == ["approval.requested"]
    assert _kinds(db, admin, ws) == ["approval.requested"]
    assert _kinds(db, editor, ws) == []
    assert _kinds(db, team["viewer"], ws) == []


def test_approve_notifies_the_author_only(db, team):
    ws, editor, owner = team["ws"], team["editor"], team["owner"]
    post = content.create_post(
        db, user_id=editor.id, workspace_id=ws.id, body="Draft", account_ids=[team["editor_account"].id], timezone="UTC"
    )
    approvals.submit(db, user_id=editor.id, workspace_id=ws.id, post_id=post.id)
    approvals.approve(db, user_id=owner.id, workspace_id=ws.id, post_id=post.id, version_number=1, comment=None)
    assert _kinds(db, editor, ws) == ["approval.approved"]
    assert _kinds(db, owner, ws) == ["approval.requested"]  # only the request from the submit step


def test_reject_notifies_the_author(db, team):
    ws, editor, owner = team["ws"], team["editor"], team["owner"]
    post = content.create_post(
        db, user_id=editor.id, workspace_id=ws.id, body="Draft", account_ids=[team["editor_account"].id], timezone="UTC"
    )
    approvals.submit(db, user_id=editor.id, workspace_id=ws.id, post_id=post.id)
    approvals.reject(db, user_id=owner.id, workspace_id=ws.id, post_id=post.id, comment="Tone")
    assert "approval.rejected" in _kinds(db, editor, ws)


def test_provider_confirmed_publish_notifies_the_author(db, team):
    ws, owner, account = team["ws"], team["owner"], team["account"]
    fake = FakeConnector()
    with override_connectors(fake):
        post = make_post(db, owner, ws, account)
        _schedule(db, owner, ws, post)
        _run(db, now=AFTER)
    assert _post(db, post).status == PostStatus.PUBLISHED
    assert "post.published" in _kinds(db, owner, ws)


def test_failed_publish_notifies_the_author(db, team):
    ws, owner, account = team["ws"], team["owner"], team["account"]
    fake = FakeConnector(publish_behaviour=[ProviderRejected("text too long")])
    with override_connectors(fake):
        post = make_post(db, owner, ws, account)
        _schedule(db, owner, ws, post)
        _run(db, now=AFTER)
    assert _post(db, post).status == PostStatus.FAILED
    assert "post.failed" in _kinds(db, owner, ws)


def test_account_needing_reconnect_notifies_approvers(db, team):
    ws, owner, admin, editor = team["ws"], team["owner"], team["admin"], team["editor"]
    worker._notify_reconnect(db, team["account"])
    db.commit()
    assert "account.action_required" in _kinds(db, owner, ws)
    assert "account.action_required" in _kinds(db, admin, ws)
    assert _kinds(db, editor, ws) == []


def test_identical_unread_notification_is_not_repeated(db, team):
    ws, owner = team["ws"], team["owner"]
    for _ in range(3):
        notify(db, workspace_id=ws.id, recipient_ids=[owner.id], kind="k", title="t", entity_type="x", entity_id="same")
    db.commit()
    assert _kinds(db, owner, ws) == ["k"]


def test_only_the_recipient_sees_and_marks_their_notifications(db, team):
    ws, owner, editor = team["ws"], team["owner"], team["editor"]
    notify(
        db, workspace_id=ws.id, recipient_ids=[owner.id], kind="k", title="Owner only", entity_type="x", entity_id="1"
    )
    db.commit()
    mine = list_for_user(db, user_id=owner.id, workspace_id=ws.id)
    assert [n.title for n in mine] == ["Owner only"]
    assert list_for_user(db, user_id=editor.id, workspace_id=ws.id) == []
    with pytest.raises(NotFound):
        mark_read(db, user_id=editor.id, workspace_id=ws.id, notification_id=mine[0].id)
    row = mark_read(db, user_id=owner.id, workspace_id=ws.id, notification_id=mine[0].id)
    assert row.read_at is not None
    assert list_for_user(db, user_id=owner.id, workspace_id=ws.id, unread_only=True) == []


def test_viewers_do_not_receive_approval_requests(db, team):
    ws, viewer = team["ws"], team["viewer"]
    post = content.create_post(
        db,
        user_id=team["editor"].id,
        workspace_id=ws.id,
        body="D",
        account_ids=[team["editor_account"].id],
        timezone="UTC",
    )
    approvals.submit(db, user_id=team["editor"].id, workspace_id=ws.id, post_id=post.id)
    assert _kinds(db, viewer, ws) == []
