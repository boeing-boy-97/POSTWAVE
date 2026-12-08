# Multi-tenant social account connections

Status: backend isolation and the OAuth lifecycle are implemented and tested. Only the Facebook Pages connector exists. Every other platform is registered as "not configured" until its developer app, review, and credentials exist.

## 1. Ownership model

- A **workspace** owns social accounts. Signing up creates a new workspace, so each independent customer gets their own accounts, posts, and audit log.
- Members of a workspace share its accounts according to role. Only owner and admin can connect, disconnect, or publish. Editors can draft. Viewers can read only.
- `social_accounts.connected_by_id` records which PostWave user authorized the connection.

**Gap:** the brief asks for each social account to belong to a specific PostWave user. The current model is workspace-owned. For independent customers this gives the same isolation. Inside a shared team workspace, an approver can disconnect a colleague's account. Changing this to user-owned accounts is a schema and behavior change, so it needs an owner decision before implementation (section 6).

## 2. Connection lifecycle

1. The customer clicks Connect. `POST /api/workspaces/{ws}/accounts/{platform}/connect`.
   - Requires the owner or admin role in that workspace.
   - Fails with `PLATFORM_NOT_AVAILABLE` when no connector is registered. Nothing is simulated.
2. The backend stores a hashed state and an encrypted PKCE verifier, with a TTL, and returns the official authorization URL.
3. The platform redirects to `GET /api/oauth/{platform}/callback`.
   - The state is consumed atomically. A replay, an expired state, or a state for another platform is rejected before any provider call.
   - The code is exchanged with the stored verifier. The account identity is then read from the provider.
   - The account is created or updated by `(workspace, platform, provider_account_id)`. Reconnecting the same platform account keeps the same record and replaces its token.
   - The customer only sees "connected" after this succeeds. The redirect carries a status, never a token.
4. Publishing uses the account's active token. Tokens are encrypted with the versioned vault.
5. If a token has expired and cannot be refreshed, the worker marks the account `ACTION_REQUIRED` with `TOKEN_EXPIRED`, fails the job without calling the platform, and sends a reconnect notification. The frontend shows "Reconnect needed".
6. Disconnect revokes the token at the platform (best effort; the local revoke always happens), marks the account `DISCONNECTED`, and cancels queued jobs for it.

## 3. Isolation controls

| Control | Where | Tested in |
|---|---|---|
| Accounts listed only for a member of the workspace | `services/accounts.py` `list_accounts` | `test_account_tenancy.py` |
| Another customer's workspace returns 403/404 and no account data | `require_member` | `test_customer_cannot_list_another_customers_workspace` |
| Posts can target only accounts in the same workspace, connected status required | `services/content.py` `_validate_targets` | `test_customer_cannot_publish_through_another_customers_account`, `..._schedule_a_post_targeting_...` |
| Error does not reveal another workspace's account | same | same test checks the message |
| Disconnect requires the account to be in the caller's workspace | `services/accounts.py` `get_account` | `test_customer_cannot_disconnect_another_customers_account` |
| Tokens never appear in any customer-facing response (accounts, posts, audit, OAuth redirect) | response models (`AccountOut` has no token fields) | `test_tokens_never_appear_in_any_customer_facing_response` |
| OAuth state single-use, hashed, platform-bound, expiring | `services/accounts.py`, `security/pkce.py` | `test_oauth.py`, `test_api.py` |
| Expired tokens do not reach the platform | `publishing/worker.py` | `test_expired_token_that_cannot_refresh_blocks_publishing_and_asks_for_reconnect` |

Note: the workspace model also has row-level security in Supabase policies (`test_rls.py`). Those tests run against a local Postgres. The live database has not been checked from this environment.

## 4. Platform status

| Platform | Status | Needed before it can connect |
|---|---|---|
| Facebook Pages | Connector implemented (OAuth, token exchange, account lookup, publish, status). One account per authorization. | Meta app ID and secret set on Render. Pages permissions reviewed by Meta for live users. |
| Instagram Business/Creator | **Not implemented.** Planned through Meta login with Page association (`instagram_business_account` on the Page). | Same Meta app. Instagram account linked to a Facebook Page. Meta review for publish permissions. |
| YouTube | Not implemented | Google OAuth app, YouTube Data API scopes, audit for public uploads. |
| LinkedIn | Not implemented | LinkedIn developer app and product approval for posting. |
| TikTok | Not implemented | TikTok developer app. The Content Posting API audit is required before public posts. Unaudited clients post to private accounts only. |
| X | Not implemented | X developer account. Pay-per-use billing. Link posts cost more per request. |
| Pinterest | Not implemented | Pinterest developer app and API access approval. |
| Bluesky | Not implemented | Not verified in this pass. |
| Mastodon | Not implemented | Each instance requires its own app registration. Not verified in this pass. |

The platform enum and the connector registry do not yet include Pinterest. Adding it needs a backend enum change.

## 5. Multiple accounts

- A customer can connect any number of accounts across platforms, and each account is selectable when composing a post.
- **Not yet:** connecting several Facebook Pages in one authorization. The current connector returns one account per callback. The fix is a connector method that returns all Pages the customer manages, and one callback that stores each. This needs the Meta app to test.

## 6. Decisions needed from the owner

1. Should social accounts belong to a specific user (with workspace sharing as an exception), or stay workspace-owned? Workspace-owned matches the current design and isolates customers. User-owned matches the brief's wording but changes the model and the permission checks.
2. Which platform should be the first new connector after Facebook? Instagram needs the same Meta app, so it is the cheapest next step.

## 7. Not verified

- Live OAuth against any platform. No real account was connected, and no developer credentials were available.
- Browser behavior of the Accounts page with real data.
- Production Supabase RLS policies.
