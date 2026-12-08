"""Per-user ownership of connected accounts inside a workspace.

Two users share a workspace: Owner A (owner role) and Admin B (admin role). A connects accounts,
B does not. Admin B must not see, publish through, or disconnect A's accounts. A third person, C,
is an independent customer with their own workspace. Connections go through the real OAuth service
functions with a fake connector standing in for the platform.
"""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.core.time import utcnow
from app.domain.enums import AccountStatus, JobStatus, Role
from app.integrations.base import ProviderAccount
from app.integrations.registry import override_connectors
from app.main import create_app
from app.models import PublishingJob, SocialAccount, User, Workspace, WorkspaceMember
from app.models.base import new_id
from app.publishing import worker
from app.services import accounts, approvals, content, scheduling
from app.services.auth import signup
from tests.fakes import FakeConnector, owned_media

PLATFORM = "INSTAGRAM"
SCHEDULE_AT = utcnow().replace(microsecond=0) + timedelta(hours=1)


class IdentityConnector(FakeConnector):
    """Each authorization code is a different external account, like real OAuth."""

    platform = PLATFORM  # type: ignore[assignment]

    def get_account(self, access_token: str) -> ProviderAccount:
        code = access_token.removeprefix("access-")
        return ProviderAccount(provider_account_id=f"ig-{code}", display_name=f"Brand {code}", handle=f"@{code}")


def _member(db, ws: Workspace, email: str, role: str) -> User:
    user, _other = signup(db, email=email, password="long-enough-pw", name=email, workspace_name=f"{email} ws")
    db.add(WorkspaceMember(id=new_id(), workspace_id=ws.id, user_id=user.id, role=role))
    db.commit()
    return user


@pytest.fixture()
def world(db):
    owner, ws = signup(db, email="owner@example.com", password="long-enough-pw", name="Owner", workspace_name="Team")
    db.commit()
    admin = _member(db, ws, "admin@example.com", Role.ADMIN)
    editor = _member(db, ws, "editor@example.com", Role.EDITOR)
    viewer = _member(db, ws, "viewer@example.com", Role.VIEWER)
    independent, other_ws = signup(
        db, email="other@example.com", password="long-enough-pw", name="Other", workspace_name="Other"
    )
    db.commit()
    return {
        "owner": owner,
        "admin": admin,
        "editor": editor,
        "viewer": viewer,
        "ws": ws,
        "independent": independent,
        "other_ws": other_ws,
    }


def _connect(db, user: User, ws: Workspace, code: str) -> SocialAccount:
    """The real start and complete service calls, with the fake platform."""
    with override_connectors(IdentityConnector()):
        url = accounts.start_connection(db, user_id=user.id, workspace_id=ws.id, platform=PLATFORM)
        state = parse_qs(urlparse(url).query)["state"][0]
        return accounts.complete_connection(db, platform=PLATFORM, state=state, code=code)


def _post_to(db, user: User, ws: Workspace, account: SocialAccount, body: str = "Hello") -> str:
    owned_media(db, user_id=user.id, workspace_id=ws.id)
    return content.create_post(
        db,
        user_id=user.id,
        workspace_id=ws.id,
        body=body,
        account_ids=[account.id],
        timezone="UTC",
        media_url="https://cdn.example.com/photo.jpg",
    ).id


# --- owner can manage their own account ---------------------------------------------------------
def test_owner_connects_and_sees_their_own_account(db, world):
    account = _connect(db, world["owner"], world["ws"], "a1")
    assert account.owner_user_id == world["owner"].id
    assert account.connected_by_id == world["owner"].id
    listed = accounts.list_accounts(db, user_id=world["owner"].id, workspace_id=world["ws"].id)
    assert [a.id for a in listed] == [account.id]


def test_owner_can_reconnect_their_own_account_without_a_new_record(db, world):
    first = _connect(db, world["owner"], world["ws"], "a1")
    again = _connect(db, world["owner"], world["ws"], "a1")
    assert again.id == first.id
    assert again.owner_user_id == world["owner"].id


def test_owner_can_disconnect_their_own_account(db, world):
    account = _connect(db, world["owner"], world["ws"], "a1")
    with override_connectors(IdentityConnector()):
        accounts.disconnect_account(db, user_id=world["owner"].id, workspace_id=world["ws"].id, account_id=account.id)
    db.refresh(account)
    assert account.status == AccountStatus.DISCONNECTED


# --- another member of the same workspace --------------------------------------------------------
def test_admin_cannot_list_another_members_accounts(db, world):
    _connect(db, world["owner"], world["ws"], "a1")
    assert accounts.list_accounts(db, user_id=world["admin"].id, workspace_id=world["ws"].id) == []


def test_admin_cannot_view_another_members_account(db, world):
    account = _connect(db, world["owner"], world["ws"], "a1")
    with pytest.raises(NotFound):
        accounts.get_owned_account(db, user_id=world["admin"].id, workspace_id=world["ws"].id, account_id=account.id)


def test_admin_cannot_disconnect_another_members_account(db, world):
    account = _connect(db, world["owner"], world["ws"], "a1")
    with pytest.raises(NotFound):
        accounts.disconnect_account(db, user_id=world["admin"].id, workspace_id=world["ws"].id, account_id=account.id)
    db.refresh(account)
    assert account.status == AccountStatus.CONNECTED  # still connected, still owned by the owner
    assert account.owner_user_id == world["owner"].id


def test_admin_cannot_publish_through_another_members_account(db, world):
    account = _connect(db, world["owner"], world["ws"], "a1")
    with pytest.raises(Unprocessable) as raised:
        _post_to(db, world["admin"], world["ws"], account)
    assert raised.value.code == "ACCOUNT_NOT_FOUND"


def test_approver_cannot_schedule_a_post_onto_another_members_account(db, world):
    account = _connect(db, world["owner"], world["ws"], "a1")
    post_id = _post_to(db, world["owner"], world["ws"], account)
    approvals.submit(db, user_id=world["owner"].id, workspace_id=world["ws"].id, post_id=post_id)
    approvals.approve(
        db, user_id=world["admin"].id, workspace_id=world["ws"].id, post_id=post_id, version_number=1, comment=None
    )
    # The admin may approve, but may not schedule the owner's account on the owner's behalf.
    with pytest.raises(Unprocessable) as raised:
        scheduling.schedule(
            db, user_id=world["admin"].id, workspace_id=world["ws"].id, post_id=post_id, scheduled_at=SCHEDULE_AT
        )
    assert raised.value.code == "ACCOUNT_NOT_FOUND"


def test_admin_cannot_connect_an_account_another_member_still_uses(db, world):
    account = _connect(db, world["owner"], world["ws"], "a1")
    with pytest.raises(Conflict) as raised:
        _connect(db, world["admin"], world["ws"], "a1")
    assert raised.value.code == "ACCOUNT_OWNED_BY_ANOTHER_MEMBER"
    db.refresh(account)
    assert account.owner_user_id == world["owner"].id  # no silent transfer


def test_editor_can_connect_their_own_account_but_cannot_schedule_it(db, world):
    account = _connect(db, world["editor"], world["ws"], "e1")
    assert account.owner_user_id == world["editor"].id
    post_id = _post_to(db, world["editor"], world["ws"], account)
    approvals.submit(db, user_id=world["editor"].id, workspace_id=world["ws"].id, post_id=post_id)
    with pytest.raises(Forbidden):
        scheduling.schedule(
            db, user_id=world["editor"].id, workspace_id=world["ws"].id, post_id=post_id, scheduled_at=SCHEDULE_AT
        )


def test_viewer_cannot_connect_accounts(db, world):
    with pytest.raises(Forbidden):
        _connect(db, world["viewer"], world["ws"], "v1")


# --- independent customers and invalid combinations ----------------------------------------------
def test_independent_customer_cannot_use_an_account_from_another_workspace(db, world):
    account = _connect(db, world["owner"], world["ws"], "a1")
    with pytest.raises(Unprocessable) as raised:
        _post_to(db, world["independent"], world["other_ws"], account)
    assert raised.value.code == "ACCOUNT_NOT_FOUND"


def test_account_id_from_another_workspace_is_not_found_for_the_owner(db, world):
    account = _connect(db, world["owner"], world["ws"], "a1")
    with pytest.raises(NotFound):
        accounts.get_owned_account(
            db, user_id=world["owner"].id, workspace_id=world["other_ws"].id, account_id=account.id
        )


def test_independent_customers_do_not_see_each_others_accounts(db, world):
    _connect(db, world["owner"], world["ws"], "a1")
    _connect(db, world["independent"], world["other_ws"], "c1")
    mine = accounts.list_accounts(db, user_id=world["independent"].id, workspace_id=world["other_ws"].id)
    assert [a.provider_account_id for a in mine] == ["ig-c1"]


# --- OAuth callback --------------------------------------------------------------------------------
def test_callback_records_the_user_who_started_the_authorization(db, world):
    """The callback has no session. Ownership comes only from the server-side state record."""
    with override_connectors(IdentityConnector()):
        url = accounts.start_connection(db, user_id=world["admin"].id, workspace_id=world["ws"].id, platform=PLATFORM)
        state = parse_qs(urlparse(url).query)["state"][0]
        account = accounts.complete_connection(db, platform=PLATFORM, state=state, code="b1")
    assert account.owner_user_id == world["admin"].id
    assert account.owner_user_id != world["owner"].id


def test_callback_state_cannot_be_reused_to_claim_a_second_account(db, world):
    from app.core.errors import AppError

    with override_connectors(IdentityConnector()):
        url = accounts.start_connection(db, user_id=world["admin"].id, workspace_id=world["ws"].id, platform=PLATFORM)
        state = parse_qs(urlparse(url).query)["state"][0]
        accounts.complete_connection(db, platform=PLATFORM, state=state, code="b1")
        with pytest.raises(AppError) as raised:
            accounts.complete_connection(db, platform=PLATFORM, state=state, code="b2")
    assert raised.value.code == "OAUTH_STATE_INVALID"


# --- execution-time revalidation -------------------------------------------------------------------
def test_publishing_revalidates_ownership_at_execution_time(db, world):
    """The owner leaves the workspace after scheduling. The job must not reach the provider."""
    account = _connect(db, world["owner"], world["ws"], "a1")
    post_id = _post_to(db, world["owner"], world["ws"], account)
    approvals.submit(db, user_id=world["owner"].id, workspace_id=world["ws"].id, post_id=post_id)
    approvals.approve(
        db, user_id=world["admin"].id, workspace_id=world["ws"].id, post_id=post_id, version_number=1, comment=None
    )
    scheduling.schedule(
        db, user_id=world["owner"].id, workspace_id=world["ws"].id, post_id=post_id, scheduled_at=SCHEDULE_AT
    )
    membership = db.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == world["ws"].id, WorkspaceMember.user_id == world["owner"].id
        )
    )
    db.delete(membership)
    db.commit()

    fake = IdentityConnector()
    with override_connectors(fake):
        worker.run_once(db, now=SCHEDULE_AT + timedelta(seconds=5), worker_id="test", max_jobs=10)

    job = db.scalars(select(PublishingJob).where(PublishingJob.post_id == post_id)).one()
    assert job.status == JobStatus.FAILED_PERMANENT
    assert job.last_error_code == "ACCOUNT_OWNER_UNAVAILABLE"
    assert fake.publish_calls == []


# --- accounts left without a known owner by the migration ----------------------------------------
def test_unresolved_account_is_visible_to_nobody_until_its_owner_claims_it(db, world):
    orphan = SocialAccount(
        id=new_id(),
        workspace_id=world["ws"].id,
        platform=PLATFORM,
        provider_account_id="ig-orphan",
        display_name="Old connection",
        scopes="",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=None,
        ownership_resolution_required=True,
    )
    db.add(orphan)
    db.commit()

    for user in (world["owner"], world["admin"]):
        assert accounts.list_accounts(db, user_id=user.id, workspace_id=world["ws"].id) == []

    # Only the person who proves control of this external account through OAuth can claim it.
    with override_connectors(IdentityConnector()):
        url = accounts.start_connection(db, user_id=world["admin"].id, workspace_id=world["ws"].id, platform=PLATFORM)
        state = parse_qs(urlparse(url).query)["state"][0]
        claimed = accounts.complete_connection(db, platform=PLATFORM, state=state, code="orphan")
    assert claimed.id == orphan.id
    assert claimed.owner_user_id == world["admin"].id
    assert claimed.ownership_resolution_required is False


def test_unresolved_account_cannot_be_targeted_by_anyone(db, world):
    orphan = SocialAccount(
        id=new_id(),
        workspace_id=world["ws"].id,
        platform=PLATFORM,
        provider_account_id="ig-orphan",
        display_name="Old connection",
        scopes="",
        status=AccountStatus.CONNECTED,
        connected_at=utcnow(),
        owner_user_id=None,
        ownership_resolution_required=True,
    )
    db.add(orphan)
    db.commit()
    with pytest.raises(Unprocessable) as raised:
        _post_to(db, world["owner"], world["ws"], orphan)
    assert raised.value.code == "ACCOUNT_NOT_FOUND"


# --- HTTP layer ---------------------------------------------------------------------------------------
@pytest.fixture()
def client(db):
    return TestClient(create_app())


def test_api_hides_another_members_account_from_list_and_disconnect(db, world, client):
    account = _connect(db, world["owner"], world["ws"], "a1")
    admin_token = client.post(
        "/api/auth/signin", json={"email": "admin@example.com", "password": "long-enough-pw"}
    ).json()["token"]
    headers = {"Authorization": f"Bearer {admin_token}"}
    ws_id = world["ws"].id

    listed = client.get(f"/api/workspaces/{ws_id}/accounts", headers=headers)
    assert listed.status_code == 200 and listed.json() == []

    disconnect = client.post(f"/api/workspaces/{ws_id}/accounts/{account.id}/disconnect", headers=headers)
    assert disconnect.status_code == 404
    db.refresh(account)
    assert account.status == AccountStatus.CONNECTED


def test_api_account_response_has_no_token_fields(db, world, client):
    _connect(db, world["owner"], world["ws"], "a1")
    owner_token = client.post(
        "/api/auth/signin", json={"email": "owner@example.com", "password": "long-enough-pw"}
    ).json()["token"]
    res = client.get(f"/api/workspaces/{world['ws'].id}/accounts", headers={"Authorization": f"Bearer {owner_token}"})
    assert res.status_code == 200
    body = res.text.lower()
    for forbidden in ("access_token", "refresh_token", "token_ct", "code_verifier", "secret"):
        assert forbidden not in body
