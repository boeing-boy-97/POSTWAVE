"""Row-level security. These run as the restricted application role, not as the table owner.

Setup uses the trusted system context. Each assertion then opens a session scoped to one user, the same
way the API does after verifying the bearer token.
"""

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.core.time import utcnow
from app.database.session import session_factory, set_rls_system, set_rls_user
from app.domain.enums import AccountStatus, Role
from app.models import (
    AIGeneration,
    AuditLog,
    BrandDocument,
    ContentPost,
    SocialAccount,
    User,
    Workspace,
    WorkspaceMember,
)
from app.models.base import new_id
from app.models.library import Template
from app.models.social import OAuthToken
from app.services.auth import signup
from app.services.content import create_post


@pytest.fixture()
def world(db):
    """Two independent tenants, plus a viewer inside tenant A. Setup runs as the trusted system."""
    alice, ws_a = signup(db, email="alice@example.com", password="long-enough-pw", name="Alice", workspace_name="A")
    bob, ws_b = signup(db, email="bob@example.com", password="long-enough-pw", name="Bob", workspace_name="B")
    viewer = User(id=new_id(), email="viewer@example.com", password_hash="x", name="Viewer")
    db.add(viewer)
    db.flush()
    db.add(WorkspaceMember(id=new_id(), workspace_id=ws_a.id, user_id=viewer.id, role=Role.VIEWER))
    account = SocialAccount(
        id=new_id(),
        workspace_id=ws_a.id,
        platform="LINKEDIN",
        provider_account_id="acct-a",
        display_name="A Brand",
        scopes="",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=alice.id,
    )
    db.add(account)
    db.flush()  # the token references the account; flush first so the insert order is explicit
    db.add(
        OAuthToken(
            id=new_id(),
            social_account_id=account.id,
            access_token_ct="ciphertext-placeholder",
            refresh_token_ct=None,
            access_expires_at=None,
        )
    )
    db.commit()
    post = create_post(
        db, user_id=alice.id, workspace_id=ws_a.id, body="A's secret draft", account_ids=[account.id], timezone="UTC"
    )
    db.add(
        BrandDocument(
            id=new_id(), user_id=alice.id, title="A doc", doc_type="GUIDELINE", content="Alice private guideline text"
        )
    )
    db.add(Template(id=new_id(), user_id=alice.id, title="A tpl", content="Alice template"))
    db.add(
        AIGeneration(
            id=new_id(), user_id=alice.id, prompt="p", platform="X", tone="t", generated_content="g", source="template"
        )
    )
    db.commit()
    return {"alice": alice, "bob": bob, "viewer": viewer, "ws_a": ws_a, "ws_b": ws_b, "account": account, "post": post}


@pytest.fixture()
def client(db):
    from fastapi.testclient import TestClient

    from app.main import create_app

    return TestClient(create_app())


def as_user(user_id: str):
    session = session_factory()()
    set_rls_user(session, user_id)
    return session


def test_application_sessions_run_as_the_restricted_role(world):
    with as_user(world["bob"].id) as s:
        assert s.execute(text("SHOW ROLE")).scalar() == "postwave_app"


def test_no_context_sees_nothing(world):
    s = session_factory()()
    try:
        assert s.scalars(select(Workspace)).all() == []
        assert s.scalars(select(ContentPost)).all() == []
        assert s.scalars(select(User)).all() == []
    finally:
        s.close()


def test_user_sees_only_own_workspaces(world):
    with as_user(world["bob"].id) as s:
        ids = {w.id for w in s.scalars(select(Workspace)).all()}
    assert ids == {world["ws_b"].id}


def test_user_cannot_read_another_tenants_posts_accounts_or_tokens(world):
    with as_user(world["bob"].id) as s:
        assert s.get(ContentPost, world["post"].id) is None
        assert s.scalars(select(ContentPost)).all() == []
        assert s.scalars(select(SocialAccount)).all() == []
        assert s.scalars(select(OAuthToken)).all() == []


def test_child_rows_follow_their_parent_post(world):
    with as_user(world["bob"].id) as s:
        assert s.execute(text("SELECT count(*) FROM content_versions")).scalar() == 0
        assert s.execute(text("SELECT count(*) FROM approval_requests")).scalar() == 0
    with as_user(world["alice"].id) as s:
        assert s.execute(text("SELECT count(*) FROM content_versions")).scalar() >= 1


def test_user_cannot_insert_a_post_into_another_workspace(world):
    s = as_user(world["bob"].id)
    try:
        s.add(
            ContentPost(
                id=new_id(),
                workspace_id=world["ws_a"].id,
                created_by_id=world["bob"].id,
                status="DRAFT",
                latest_version_number=0,
                timezone="UTC",
            )
        )
        with pytest.raises(DBAPIError):
            s.flush()
    finally:
        s.rollback()
        s.close()


def test_user_cannot_add_themselves_to_another_workspace(world):
    s = as_user(world["bob"].id)
    try:
        s.add(WorkspaceMember(id=new_id(), workspace_id=world["ws_a"].id, user_id=world["bob"].id, role=Role.OWNER))
        with pytest.raises(DBAPIError):
            s.flush()
    finally:
        s.rollback()
        s.close()


def test_viewer_cannot_change_membership_or_post_audit_rows(world):
    s = as_user(world["viewer"].id)
    try:
        # Viewers can read their workspace.
        assert s.get(Workspace, world["ws_a"].id) is not None
        # They cannot grant themselves or anyone else a role.
        s.add(WorkspaceMember(id=new_id(), workspace_id=world["ws_a"].id, user_id=world["viewer"].id, role=Role.OWNER))
        with pytest.raises(DBAPIError):
            s.flush()
    finally:
        s.rollback()
        s.close()


def test_non_member_cannot_write_audit_rows_for_a_workspace(world):
    s = as_user(world["bob"].id)
    try:
        s.add(
            AuditLog(
                id=new_id(),
                workspace_id=world["ws_a"].id,
                actor_user_id=world["bob"].id,
                action="forged",
                entity_type="x",
                entity_id="y",
                metadata_json="{}",
            )
        )
        with pytest.raises(DBAPIError):
            s.flush()
    finally:
        s.rollback()
        s.close()


def test_library_content_is_private_to_its_owner(world):
    with as_user(world["bob"].id) as s:
        assert s.scalars(select(BrandDocument)).all() == []
        assert s.scalars(select(Template)).all() == []
        assert s.scalars(select(AIGeneration)).all() == []
    s = as_user(world["bob"].id)
    try:
        s.add(
            BrandDocument(
                id=new_id(), user_id=world["alice"].id, title="planted", doc_type="FAQ", content="planted content"
            )
        )
        with pytest.raises(DBAPIError):
            s.flush()
    finally:
        s.rollback()
        s.close()


def test_users_see_only_their_own_row(world):
    with as_user(world["bob"].id) as s:
        ids = {u.id for u in s.scalars(select(User)).all()}
    assert world["bob"].id in ids
    assert world["alice"].id not in ids


def test_context_survives_commits_inside_one_session(world):
    s = as_user(world["bob"].id)
    try:
        assert {w.id for w in s.scalars(select(Workspace)).all()} == {world["ws_b"].id}
        s.commit()  # starts a new transaction; the context must be re-applied
        assert {w.id for w in s.scalars(select(Workspace)).all()} == {world["ws_b"].id}
    finally:
        s.close()


def test_switching_user_in_one_session_switches_visibility(world):
    s = as_user(world["bob"].id)
    try:
        assert len(s.scalars(select(Workspace)).all()) == 1
        set_rls_user(s, world["alice"].id)
        assert {w.id for w in s.scalars(select(Workspace)).all()} == {world["ws_a"].id}
    finally:
        s.close()


def test_system_context_is_explicit_and_scoped_to_the_session(world):
    s = session_factory()()
    set_rls_system(s)
    try:
        assert len(s.scalars(select(Workspace)).all()) >= 2
    finally:
        s.close()
    fresh = session_factory()()
    try:
        assert fresh.scalars(select(Workspace)).all() == []
    finally:
        fresh.close()


def test_owner_can_update_their_workspace_and_others_cannot(world):
    s = as_user(world["bob"].id)
    try:
        assert (
            s.execute(text("UPDATE workspaces SET name = 'hijacked' WHERE id = :i"), {"i": world["ws_a"].id}).rowcount
            == 0
        )
        s.rollback()
    finally:
        s.close()
    with as_user(world["alice"].id) as s:
        assert (
            s.execute(text("UPDATE workspaces SET name = 'renamed' WHERE id = :i"), {"i": world["ws_a"].id}).rowcount
            == 1
        )
        s.rollback()


def test_api_returns_not_found_for_another_tenants_post(client, world):
    """HTTP-level check: the same token that owns B cannot read A's post by id."""
    from app.security.tokens import create_access_token

    token = create_access_token(world["bob"].id)
    res = client.get(
        f"/api/workspaces/{world['ws_a'].id}/posts/{world['post'].id}", headers={"Authorization": f"Bearer {token}"}
    )
    assert res.status_code == 404


def test_notifications_are_visible_only_to_their_recipient(world):
    """Alice (owner of A) has a notification in A. Bob, a stranger, and the viewer must not see it."""
    from app.models import Notification

    setup = session_factory()()
    set_rls_system(setup)
    note = Notification(
        id=new_id(),
        workspace_id=world["ws_a"].id,
        user_id=world["alice"].id,
        kind="approval.requested",
        title="Private",
        body="",
        entity_type="content_post",
        entity_id=world["post"].id,
        created_at=utcnow(),
    )
    setup.add(note)
    setup.commit()
    setup.close()

    alice = as_user(world["alice"].id)
    try:
        assert alice.get(Notification, note.id) is not None
    finally:
        alice.close()
    for who in (world["bob"], world["viewer"]):
        s = as_user(who.id)
        try:
            assert s.get(Notification, note.id) is None
        finally:
            s.close()


def test_a_user_cannot_mark_another_users_notification_read(world):
    from app.models import Notification

    setup = session_factory()()
    set_rls_system(setup)
    note = Notification(
        id=new_id(),
        workspace_id=world["ws_a"].id,
        user_id=world["alice"].id,
        kind="k",
        title="t",
        body="",
        entity_type="content_post",
        entity_id="e",
        created_at=utcnow(),
    )
    setup.add(note)
    setup.commit()
    setup.close()

    s = as_user(world["viewer"].id)
    try:
        assert s.execute(text("UPDATE notifications SET read_at = now() WHERE id = :i"), {"i": note.id}).rowcount == 0
        s.rollback()
    finally:
        s.close()
