"""Row-level security for per-user account ownership.

Setup runs as the trusted system. Each assertion then opens a session scoped to one user, the way the
API does after verifying the bearer token. Both users below are members of the same workspace, so
any leak would come from the owner rules, not from workspace membership.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from app.core.time import utcnow
from app.database.session import session_factory, set_rls_system, set_rls_user
from app.domain.enums import AccountStatus, JobStatus, Role
from app.integrations.base import TokenSet
from app.models import OAuthState, PublishingJob, SocialAccount, WorkspaceMember
from app.models.base import new_id
from app.models.social import OAuthToken
from app.services import accounts, content
from app.services.auth import signup
from tests.fakes import owned_media


@pytest.fixture()
def world(db):
    alice, ws = signup(db, email="alice@example.com", password="long-enough-pw", name="Alice", workspace_name="Team")
    bob, _ = signup(db, email="bob@example.com", password="long-enough-pw", name="Bob", workspace_name="Bob WS")
    db.add(WorkspaceMember(id=new_id(), workspace_id=ws.id, user_id=bob.id, role=Role.ADMIN))
    db.commit()

    account = SocialAccount(
        id=new_id(),
        workspace_id=ws.id,
        platform="INSTAGRAM",
        provider_account_id="ig-alice",
        display_name="Alice Brand",
        scopes="",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        connected_by_id=alice.id,
        owner_user_id=alice.id,
    )
    db.add(account)
    db.flush()
    accounts.store_tokens(
        db, account, TokenSet(access_token="ig-secret-token", refresh_token="ig-secret-token"), utcnow()
    )
    db.commit()

    owned_media(db, user_id=alice.id, workspace_id=ws.id, url="https://cdn.example.com/a.jpg")
    post = content.create_post(
        db,
        user_id=alice.id,
        workspace_id=ws.id,
        body="Hi",
        account_ids=[account.id],
        timezone="UTC",
        media_url="https://cdn.example.com/a.jpg",
    )
    job = PublishingJob(
        id=new_id(),
        workspace_id=ws.id,
        post_id=post.id,
        social_account_id=account.id,
        version_number=1,
        idempotency_key=f"pub:{post.id}:v1:{account.id}",
        status=JobStatus.QUEUED,
        available_at=utcnow() + timedelta(hours=1),
        max_attempts=5,
    )
    db.add(job)
    state = OAuthState(
        id=new_id(),
        state_hash="a" * 64,
        workspace_id=ws.id,
        user_id=alice.id,
        platform="INSTAGRAM",
        code_verifier_ct="ct",
        expires_at=utcnow() + timedelta(minutes=10),
    )
    db.add(state)
    db.commit()
    return {"alice": alice, "bob": bob, "ws": ws, "account": account, "post": post, "job": job, "state": state}


def as_user(user_id: str):
    session = session_factory()()
    set_rls_user(session, user_id)
    return session


def test_owner_sees_their_account_job_token_and_state(world):
    with as_user(world["alice"].id) as s:
        assert [a.id for a in s.scalars(select(SocialAccount)).all()] == [world["account"].id]
        assert [j.id for j in s.scalars(select(PublishingJob)).all()] == [world["job"].id]
        assert len(s.scalars(select(OAuthToken)).all()) == 1
        assert len(s.scalars(select(OAuthState)).all()) == 1


def test_workspace_admin_cannot_read_another_members_account_job_token_or_state(world):
    """Bob is an admin of Alice's workspace. Workspace membership alone grants none of these rows."""
    with as_user(world["bob"].id) as s:
        assert s.scalars(select(SocialAccount)).all() == []
        assert s.get(SocialAccount, world["account"].id) is None
        assert s.scalars(select(PublishingJob)).all() == []
        assert s.scalars(select(OAuthToken)).all() == []
        assert s.scalars(select(OAuthState)).all() == []


def test_admin_cannot_insert_an_account_owned_by_another_user(world):
    with pytest.raises(DBAPIError), as_user(world["bob"].id) as s:
        s.add(
            SocialAccount(
                id=new_id(),
                workspace_id=world["ws"].id,
                platform="INSTAGRAM",
                provider_account_id="ig-impersonate",
                display_name="Impersonation",
                scopes="",
                status=AccountStatus.CONNECTED,
                connected_at=utcnow(),
                owner_user_id=world["alice"].id,
            )
        )
        s.commit()


def test_admin_cannot_reassign_another_members_account_to_themselves(world):
    with as_user(world["bob"].id) as s:
        result = s.execute(
            update(SocialAccount).where(SocialAccount.id == world["account"].id).values(owner_user_id=world["bob"].id)
        )
        s.commit()
        assert result.rowcount == 0  # invisible rows cannot be updated
    with set_system() as s:
        assert s.get(SocialAccount, world["account"].id).owner_user_id == world["alice"].id


def test_admin_cannot_insert_a_publishing_job_for_another_members_account(world):
    with pytest.raises(DBAPIError), as_user(world["bob"].id) as s:
        s.add(
            PublishingJob(
                id=new_id(),
                workspace_id=world["ws"].id,
                post_id=world["post"].id,
                social_account_id=world["account"].id,
                version_number=1,
                idempotency_key="pub:forged",
                status=JobStatus.QUEUED,
                available_at=utcnow(),
                max_attempts=5,
            )
        )
        s.commit()


def test_removed_owner_loses_access_to_their_account(world):
    with set_system() as s:
        membership = s.scalar(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == world["ws"].id, WorkspaceMember.user_id == world["alice"].id
            )
        )
        s.delete(membership)
        s.commit()
    with as_user(world["alice"].id) as s:
        assert s.scalars(select(SocialAccount)).all() == []
        assert s.scalars(select(OAuthToken)).all() == []


def test_owner_cannot_see_state_issued_to_another_user(world):
    other_state = OAuthState(
        id=new_id(),
        state_hash="b" * 64,
        workspace_id=world["ws"].id,
        user_id=world["bob"].id,
        platform="INSTAGRAM",
        code_verifier_ct="ct",
        expires_at=utcnow() + timedelta(minutes=10),
    )
    with set_system() as s:
        s.add(other_state)
        s.commit()
    with as_user(world["alice"].id) as s:
        ids = {row.id for row in s.scalars(select(OAuthState)).all()}
    assert other_state.id not in ids
    assert world["state"].id in ids


def test_no_context_sees_no_accounts_or_tokens(world):
    s = session_factory()()
    try:
        assert s.scalars(select(SocialAccount)).all() == []
        assert s.scalars(select(OAuthToken)).all() == []
        assert s.scalars(select(PublishingJob)).all() == []
    finally:
        s.close()


def test_ownership_policies_are_installed_on_the_expected_tables(world):
    with set_system() as s:
        rows = s.execute(
            text(
                "SELECT tablename, policyname FROM pg_policies WHERE schemaname = 'public' "
                "AND tablename IN ('social_accounts','oauth_states','publishing_jobs') ORDER BY tablename"
            )
        ).all()
    names = {(r.tablename, r.policyname) for r in rows}
    assert ("social_accounts", "social_accounts_owner") in names
    assert ("oauth_states", "oauth_states_owner") in names
    assert ("publishing_jobs", "publishing_jobs_owner") in names
    assert ("social_accounts", "social_accounts_tenant") not in names


class set_system:
    """Context manager: a session on the trusted system path. Used only for test setup and checks."""

    def __enter__(self):
        self.session = session_factory()()
        set_rls_system(self.session)
        return self.session

    def __exit__(self, *exc):
        self.session.close()
        return False
