# Multi-tenant social account connections

Status: per-user ownership is implemented, enforced in the database (row-level security) and in the backend, and tested with two users. The migration has not been run against production. Platforms: Facebook Pages (connector existed before this change) and Instagram (new, Instagram API with Instagram Login). Every other platform is registered as "not configured" until its developer app, review, and credentials exist.

See also: `docs/USER_OWNERSHIP_MIGRATION.md` (schema before and after, migration, rollback), `docs/INSTAGRAM_INTEGRATION.md` (Meta setup and the Instagram flow), `docs/POSTWAVE_IMPLEMENTATION_REPORT.md` (what was built and what was verified).

## 1. Ownership model

Each connected social account belongs to:

- one **workspace** (`social_accounts.workspace_id`),
- one **PostWave user**, the person who authorized the connection (`social_accounts.owner_user_id`),
- one **platform** (`platform`), and
- one **external identity** (`provider_account_id`). The unique key is `(workspace_id, platform, provider_account_id)`, so one external account has exactly one owner per workspace.

Rules, as implemented:

- Only the owner can view, refresh, publish through, schedule, retry, change settings for, disconnect, or select the account. Requests from anyone else get the same answer as a missing account (404 or "not available to you"), so the response does not reveal that the account exists.
- **Workspace admins do not override ownership.** An admin can approve a post, but cannot schedule or publish through another member's account. Any future delegation needs its own permission model and is not implemented.
- The acting user always comes from the server session (`current_user`). The backend never trusts a user, workspace, or owner id sent by the frontend.
- Connecting requires the editor, admin, or owner role (`Role.WRITERS`). Scheduling, approval, and publishing require owner or admin (`Role.APPROVERS`) and, for scheduling and publishing through an account, that the caller is the account owner.
- Disconnect requires the owner and a writer role.

### Reconnect and ownership transfer

A connection callback only creates or changes ownership in these cases:

| Situation | Result |
|---|---|
| New external account | Created, owned by the user who completed the OAuth flow. |
| Owner reconnects their own account | Same record, new token. |
| Account with unknown owner from the migration (`ownership_resolution_required`) | The user who proves control of that external account through OAuth claims it. Audited as `account.ownership_claimed`. |
| Previous owner disconnected the account, or is no longer a workspace member | The new owner can take it through a new OAuth connection. Audited as `account.ownership_reassigned`, with the previous owner recorded. |
| Active account owned by another member | **Refused**: `ACCOUNT_OWNED_BY_ANOTHER_MEMBER` (409). Ownership is never transferred silently. |

Reassignment after a disconnect is the one path where an account changes hands. It needs a fresh OAuth authorization by the new owner and leaves an audit entry. Review this rule before release if you prefer that only the original owner can reconnect.

## 2. Connection lifecycle

1. The user clicks Connect. `POST /api/workspaces/{ws}/accounts/{platform}/connect`.
   - Requires the editor, admin, or owner role.
   - Fails with `PLATFORM_NOT_AVAILABLE` when the platform is not configured. Nothing is simulated.
2. The backend stores a hashed, single-use state. The state is bound to the platform, the user, and the workspace, and it expires after `OAUTH_STATE_TTL_SECONDS` (default 600 seconds). It returns the official authorization URL.
3. The platform redirects to `GET /api/oauth/{platform}/callback`.
   - The state is consumed atomically. A replay, an expired state, or a state for another platform is rejected before any provider call.
   - The code is exchanged by the server. The account identity is read from the provider.
   - The account is created or updated under the ownership rules above.
   - The browser is redirected to `/accounts` with a status and a short reason code. The redirect never carries a token. The page shows "connected" only when the callback has completed.
4. Publishing uses the account's active token. Tokens are encrypted with the versioned vault and are bound to their row id.
5. A token that has expired and cannot be refreshed marks the account `ACTION_REQUIRED` (`TOKEN_EXPIRED`). The worker fails the job without calling the platform.
6. Disconnect revokes the token at the platform where the platform supports it, marks the account `DISCONNECTED`, and cancels queued jobs for it.

## 3. Publishing revalidation

The publishing worker runs as the system. It does not trust the state at scheduling time. Before any provider call, `process_job`:

1. Confirms the post is still `PUBLISHING` and the job's version is still the approved version.
2. Confirms the account is `CONNECTED`.
3. Confirms the owner still exists as a member of the workspace with an approver role. Otherwise the job fails permanently with `ACCOUNT_OWNER_UNAVAILABLE`. An account with no owner fails with `ACCOUNT_OWNER_UNRESOLVED`. No token is read and no provider is called.
4. Confirms the token is usable and not expired.

## 4. Row-level security

Sessions run as the non-bypass role `postwave_app`. Policies key off `app.user_id` (set for each request from the session) and `app.system` (set only for sign-in, the OAuth callback, and the worker).

| Table | Policy | Who can read or write |
|---|---|---|
| `social_accounts` | `social_accounts_owner` | The owner, while still a workspace member. System paths. |
| `oauth_states` | `oauth_states_owner` | The user who started the authorization. System paths. |
| `publishing_jobs` | `publishing_jobs_owner` | The owner of the target account. System paths. |
| `oauth_tokens` | inherits through `social_accounts` | Same as the account. Token ciphertext is never returned by any API. |
| `content_versions`, `approval_requests`, `publishing_attempts` | inherit through `content_posts` or `publishing_jobs` | Same as their parent. |
| `content_posts` | `content_posts_tenant` (workspace member) | **Any workspace member can read drafts.** See the known limits below. |
| `brand_documents`, `templates`, `campaigns`, `ai_generations` | per user | Creator only. |

The RLS tests (`backend/tests/test_rls_accounts.py`) connect as the application role with two users. They check that user B cannot read, insert, or reassign user A's accounts, tokens, states, or jobs, and that an admin of the same workspace cannot either.

### Known limits (review before release)

- **`content_posts` stays visible to all workspace members.** Approvers must read drafts to approve them. Post text and media are therefore shared inside a workspace. Account-level actions (targeting, scheduling, publishing) are still enforced by the owner rules. If post text must be private to its author, that needs a separate design.
- **Editors can now connect accounts they own.** Previously only owner and admin could connect. This is a permission change that was made by decision. It is flagged for review. An editor's own accounts still cannot be approved, scheduled, or published by the editor, because approval and publishing need an approver role.
- The RLS tests run against a local Postgres. The production database has not been checked from this environment.

## 5. Platform status

| Platform | Status | Needed before it can connect |
|---|---|---|
| Facebook Pages | Connector implemented (OAuth, token exchange, account lookup, text publish, status). One Page per authorization. | Meta app ID and secret set on Render. Pages permissions reviewed by Meta for live users. |
| Instagram (Business or Creator) | Connector implemented with the Instagram API with Instagram Login. Image and video publishing. Mock-tested. **Live OAuth and publishing not verified.** | See `docs/INSTAGRAM_INTEGRATION.md`. |
| YouTube | Not implemented | Google OAuth app, YouTube Data API scopes, audit for public uploads. |
| LinkedIn | Not implemented | LinkedIn developer app and product approval for posting. |
| TikTok | Not implemented | TikTok developer app. Unaudited clients post to private accounts only. |
| X | Not implemented | X developer account. Pay-per-use billing. |
| Pinterest | Not implemented | Pinterest developer app and API access approval. |
| Bluesky, Mastodon | Not implemented | Not verified in this pass. |

## 6. Multiple accounts

- A user can connect any number of accounts across platforms, and each is selectable in the composer. Each external identity is stored independently.
- **Facebook keeps one account per authorization.** The connector requires exactly one Page per authorization. Multiple Pages are not supported, and the UI does not claim they are.
- Instagram accounts are one per authorization as well. The Instagram account must be Business or Creator, and personal accounts are refused.

## 7. Decisions still open

1. Confirm the reassignment rule in section 1 (reassignment after disconnect or departure).
2. Confirm that editors may connect their own accounts (permission change).
3. Decide whether post drafts should be private to their author within a workspace (section 4).
