"""Social account connection through official OAuth 2.0 with PKCE."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, BadGateway, Conflict, NotFound, PlatformNotAvailable, Unprocessable
from app.core.time import utcnow
from app.domain.enums import AccountStatus, Platform, Role
from app.domain.usage import CONNECTED_ACCOUNTS
from app.integrations.base import ProviderError, TokenSet
from app.integrations.registry import get_connector
from app.models import OAuthState, OAuthToken, SocialAccount
from app.models.base import new_id
from app.security.pkce import code_challenge_s256, hash_state, new_code_verifier, new_state
from app.security.vault import get_vault
from app.services import usage
from app.services.audit import record
from app.services.publishing_jobs import cancel_jobs_for_account
from app.services.workspaces import membership_for, require_member


def normalize_platform(platform: str) -> str:
    value = platform.strip().upper()
    if value not in Platform.ALL:
        raise Unprocessable(f"Unsupported platform '{platform}'.", code="UNSUPPORTED_PLATFORM")
    return value


def redirect_uri_for(platform: str) -> str:
    settings = get_settings()
    if platform == Platform.INSTAGRAM and settings.instagram_redirect_uri:
        # Must match exactly one OAuth redirect URI registered in the Instagram app settings.
        return settings.instagram_redirect_uri
    if platform == Platform.THREADS and settings.threads_redirect_uri:
        # Must match exactly one of the valid OAuth redirect URIs in the Threads app settings.
        return settings.threads_redirect_uri
    if platform == Platform.LINKEDIN and settings.linkedin_redirect_uri:
        # Must match exactly one of the Redirect URLs in the LinkedIn app's Auth settings.
        return settings.linkedin_redirect_uri
    if platform == Platform.X and settings.x_redirect_uri:
        # Must match exactly one of the callback URLs in the X app's OAuth 2.0 settings.
        return settings.x_redirect_uri
    base = settings.public_api_url.rstrip("/")
    return f"{base}/api/oauth/{platform.lower()}/callback"


def _require_connector(platform: str):
    connector = get_connector(platform)
    if connector is None or not connector.CAPABILITIES:
        raise PlatformNotAvailable(
            f"{platform} is not connected to its official API yet. Connecting it is not available.",
        )
    return connector


def start_connection(
    db: Session, *, user_id: str, workspace_id: str, platform: str, now: datetime | None = None
) -> str:
    platform = normalize_platform(platform)
    # Any writer may connect an account they will own. Scheduling and publishing stay approver-only.
    require_member(db, user_id, workspace_id, Role.WRITERS)
    connector = _require_connector(platform)
    usage.enforce(db, workspace_id=workspace_id, metric=CONNECTED_ACCOUNTS)

    now = now or utcnow()
    verifier = new_code_verifier()
    state = new_state()
    state_id = new_id()
    db.add(
        OAuthState(
            id=state_id,
            state_hash=hash_state(state),
            workspace_id=workspace_id,
            user_id=user_id,
            platform=platform,
            code_verifier_ct=get_vault().encrypt(verifier, context=f"oauth_state:{state_id}:verifier"),
            expires_at=now + timedelta(seconds=get_settings().oauth_state_ttl_seconds),
        )
    )
    url = connector.authorize_url(
        state=state,
        code_challenge=code_challenge_s256(verifier),
        redirect_uri=redirect_uri_for(platform),
    )
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="account.connect_started",
        entity_type="platform",
        entity_id=platform,
    )
    db.commit()
    return url


def complete_connection(
    db: Session, *, platform: str, state: str, code: str, now: datetime | None = None
) -> SocialAccount:
    platform = normalize_platform(platform)
    now = now or utcnow()

    # Consume the state atomically. Only one callback can win, and an expired or unknown state
    # fails. The consumption is committed before any provider call, so a replayed or failed
    # exchange cannot be retried with the same state.
    consumed = db.execute(
        update(OAuthState)
        .where(
            OAuthState.state_hash == hash_state(state),
            OAuthState.platform == platform,
            OAuthState.consumed_at.is_(None),
            OAuthState.expires_at > now,
        )
        .values(consumed_at=now)
        .returning(OAuthState.id, OAuthState.workspace_id, OAuthState.user_id, OAuthState.code_verifier_ct)
    ).first()
    if consumed is None:
        db.rollback()
        raise _state_error()
    db.commit()

    require_member(db, consumed.user_id, consumed.workspace_id, Role.WRITERS)
    verifier = get_vault().decrypt(consumed.code_verifier_ct, context=f"oauth_state:{consumed.id}:verifier")
    connector = _require_connector(platform)

    try:
        tokens = connector.exchange_code(code=code, code_verifier=verifier, redirect_uri=redirect_uri_for(platform))
        info = connector.get_account(tokens.access_token)
    except ProviderError as exc:
        raise BadGateway(
            "The platform did not complete the authorization. Please try again.",
            code="PROVIDER_EXCHANGE_FAILED",
            details={"provider_code": exc.code},
        ) from exc

    account = db.scalar(
        select(SocialAccount).where(
            SocialAccount.workspace_id == consumed.workspace_id,
            SocialAccount.platform == platform,
            SocialAccount.provider_account_id == info.provider_account_id,
        )
    )
    action = "account.connected"
    metadata: dict[str, object] = {"platform": platform}
    if account is None:
        account = SocialAccount(
            id=new_id(),
            workspace_id=consumed.workspace_id,
            platform=platform,
            provider_account_id=info.provider_account_id,
            connected_at=now,
            owner_user_id=consumed.user_id,
        )
        db.add(account)
    elif account.owner_user_id == consumed.user_id:
        # The owner reconnects their own account: same record, new token.
        metadata["reconnected"] = True
    elif account.owner_user_id is None and account.ownership_resolution_required:
        # Unknown-owner record from the migration. The person who proves control through OAuth claims it.
        action = "account.ownership_claimed"
        account.owner_user_id = consumed.user_id
        account.ownership_resolution_required = False
    elif _can_reassign(db, account):
        # The previous owner disconnected it, or is no longer a member. Ownership moves only through this
        # explicit, audited connection by the new owner. The old owner is recorded in the audit trail.
        action = "account.ownership_reassigned"
        metadata["previous_owner_id"] = account.owner_user_id
        account.owner_user_id = consumed.user_id
    else:
        # Never move an active account from another member silently.
        raise Conflict(
            "This account is already connected to PostWave by another member of this workspace. "
            "That member must disconnect it before you can connect it.",
            code="ACCOUNT_OWNED_BY_ANOTHER_MEMBER",
        )

    account.display_name = info.display_name[:255]
    account.handle = info.handle[:255] if info.handle else None
    account.account_type = info.account_type[:32] if info.account_type else None
    account.scopes = ",".join(tokens.scopes)
    account.status = AccountStatus.CONNECTED
    account.last_error_code = None
    account.connected_by_id = consumed.user_id
    account.connected_at = now
    account.disconnected_at = None
    db.flush()

    store_tokens(db, account, tokens, now)
    record(
        db,
        workspace_id=consumed.workspace_id,
        actor_user_id=consumed.user_id,
        action=action,
        entity_type="social_account",
        entity_id=account.id,
        metadata=metadata,
    )
    db.commit()
    return account


def _can_reassign(db: Session, account: SocialAccount) -> bool:
    """An account may change owner only when its current owner has disconnected it or left the workspace."""
    if account.status == AccountStatus.DISCONNECTED:
        return True
    if account.owner_user_id is None:
        return False
    return membership_for(db, account.owner_user_id, account.workspace_id) is None


def _state_error() -> AppError:
    return AppError(
        "This authorization request is invalid, expired, or was already used. Start the connection again.",
        code="OAUTH_STATE_INVALID",
    )


def store_tokens(db: Session, account: SocialAccount, tokens: TokenSet, now: datetime) -> OAuthToken:
    """Encrypt and store a new token set. Previously active tokens are revoked."""
    vault = get_vault()
    for previous in db.scalars(
        select(OAuthToken).where(OAuthToken.social_account_id == account.id, OAuthToken.revoked_at.is_(None))
    ):
        previous.revoked_at = now

    token_id = new_id()
    row = OAuthToken(
        id=token_id,
        social_account_id=account.id,
        access_token_ct=vault.encrypt(tokens.access_token, context=f"oauth_token:{token_id}:access"),
        refresh_token_ct=(
            vault.encrypt(tokens.refresh_token, context=f"oauth_token:{token_id}:refresh")
            if tokens.refresh_token
            else None
        ),
        access_expires_at=tokens.expires_at,
    )
    db.add(row)
    db.flush()
    return row


def active_token(db: Session, account_id: str) -> OAuthToken | None:
    return db.scalar(
        select(OAuthToken)
        .where(OAuthToken.social_account_id == account_id, OAuthToken.revoked_at.is_(None))
        .order_by(OAuthToken.created_at.desc(), OAuthToken.id.desc())
    )


def list_accounts(db: Session, *, user_id: str, workspace_id: str) -> list[SocialAccount]:
    """Only the caller's own accounts. Other members' accounts are not listed, even for admins."""
    require_member(db, user_id, workspace_id)
    return list(
        db.scalars(
            select(SocialAccount)
            .where(SocialAccount.workspace_id == workspace_id, SocialAccount.owner_user_id == user_id)
            .order_by(SocialAccount.connected_at.desc())
        )
    )


def get_owned_account(db: Session, *, user_id: str, workspace_id: str, account_id: str) -> SocialAccount:
    """The account only if the caller owns it. Anything else looks identical to a missing account."""
    account = db.scalar(
        select(SocialAccount).where(
            SocialAccount.id == account_id,
            SocialAccount.workspace_id == workspace_id,
            SocialAccount.owner_user_id == user_id,
        )
    )
    if account is None:
        raise NotFound("Account not found.")
    return account


def disconnect_account(
    db: Session, *, user_id: str, workspace_id: str, account_id: str, now: datetime | None = None
) -> SocialAccount:
    now = now or utcnow()
    require_member(db, user_id, workspace_id, Role.WRITERS)
    # Owner only. A workspace admin cannot disconnect another member's account.
    account = get_owned_account(db, user_id=user_id, workspace_id=workspace_id, account_id=account_id)
    if account.status == AccountStatus.DISCONNECTED:
        raise Conflict("This account is already disconnected.", code="ALREADY_DISCONNECTED")

    revoke_note = None
    token = active_token(db, account.id)
    connector = get_connector(account.platform)
    if token is not None and connector is not None and connector.CAPABILITIES:
        try:
            connector.revoke(get_vault().decrypt(token.access_token_ct, context=f"oauth_token:{token.id}:access"))
        except Exception as exc:  # provider revoke is best-effort; local revocation always happens
            revoke_note = type(exc).__name__

    for row in db.scalars(
        select(OAuthToken).where(OAuthToken.social_account_id == account.id, OAuthToken.revoked_at.is_(None))
    ):
        row.revoked_at = now

    account.status = AccountStatus.DISCONNECTED
    account.disconnected_at = now
    cancelled = cancel_jobs_for_account(db, account=account, reason="ACCOUNT_DISCONNECTED", now=now)
    record(
        db,
        workspace_id=workspace_id,
        actor_user_id=user_id,
        action="account.disconnected",
        entity_type="social_account",
        entity_id=account.id,
        metadata={"platform": account.platform, "cancelled_jobs": cancelled, "provider_revoke_error": revoke_note},
    )
    db.commit()
    return account
