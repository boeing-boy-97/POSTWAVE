# User ownership migration

Revision: `f4a5b6c7d8e9` (`backend/migrations/versions/20261208_f4a5b6c7d8e9_user_owned_accounts.py`), down_revision `e3f4a5b6c7d8`.

Status: written and exercised by the test suite on a local Postgres. **Not run against production.** Run it only after the steps in section 5.

## 1. Schema before this migration

Recorded from the revisions in `backend/migrations/versions/` before `f4a5b6c7d8e9`.

### `social_accounts`

| Column | Type | Notes |
|---|---|---|
| `id` | VARCHAR(36) PK | |
| `workspace_id` | VARCHAR(36) FK `workspaces.id` | The owning workspace. |
| `platform` | VARCHAR | Platform enum. |
| `provider_account_id` | VARCHAR | External identity. |
| `display_name`, `handle` | VARCHAR | From the provider. |
| `status` | VARCHAR | `CONNECTED`, `ACTION_REQUIRED`, `DISCONNECTED`, ... |
| `scopes` | TEXT | Granted scopes. |
| `connected_at`, `disconnected_at` | TIMESTAMP | |
| `connected_by_id` | VARCHAR(36) FK `users.id`, nullable | The user who authorized the connection, where known. |
| `last_error_code` | VARCHAR | |

Constraint: `UNIQUE (workspace_id, platform, provider_account_id)`.

Access: any workspace member could read the rows (`social_accounts_tenant`, `app_member_of(workspace_id)`).

### `oauth_tokens`

Encrypted token rows (`access_token_ct`, `refresh_token_ct`, `access_expires_at`), one per account, bound to the row id. Access inherited the account policy through `EXISTS`.

### `oauth_states`

Hashed state, encrypted PKCE verifier, `user_id`, `workspace_id`, platform, `expires_at`, single-use. Policy `oauth_states_tenant`: any workspace member.

### `publishing_jobs`

Per post, per account, per version. Policy `publishing_jobs_tenant`: any workspace member.

### `content_posts`, `content_versions`, `approval_requests`, `publishing_attempts`

`content_posts`: workspace member policy. The other three inherit through their parent.

`content_versions` had no media columns. `publishing_jobs` had no container id. `publishing_attempts.outcome` did not include `PROCESSING`.

## 2. Schema changes

| Table | Change |
|---|---|
| `social_accounts` | Add `owner_user_id` VARCHAR(36) NULL FK `users.id` ON DELETE SET NULL. Add index `ix_social_accounts_owner_user_id`. Add `account_type` VARCHAR(32) NULL. Add `ownership_resolution_required` BOOLEAN NOT NULL DEFAULT FALSE. |
| `content_versions` | Add `media_url` TEXT NULL, `media_type` VARCHAR(16) NULL. Check: type is `IMAGE` or `VIDEO`. Check: URL and type are both set or both null. |
| `publishing_jobs` | Add `provider_container_id` VARCHAR(255) NULL. |
| `publishing_attempts` | Outcome check extended with `PROCESSING`. |
| RLS | `social_accounts_tenant` replaced by `social_accounts_owner`. `oauth_states_tenant` replaced by `oauth_states_owner`. `publishing_jobs_tenant` replaced by `publishing_jobs_owner`. `content_posts` and `oauth_tokens` policies are unchanged. |

Nothing is deleted. No existing row, token, or ciphertext is rewritten.

## 3. Ownership backfill

The migration runs these updates in order:

1. `owner_user_id = connected_by_id` for every account where `connected_by_id` is known. That user is the person who completed the official authorization, so it is the reliable owner.
2. `ownership_resolution_required = TRUE` for every account still without an owner.

Consequences:

- **No account is assigned to a workspace admin.** Admins are never a default owner.
- Accounts whose original connector is not known stay unowned. Nobody can publish through them, and they show up in the ownership queue (section 6).
- The migration does not decide who owns an account from its name, workspace role, or creation order.

## 4. Facebook connections and tokens

- Facebook rows keep their ids, tokens, scopes, status, and history. The migration only adds columns and changes policies.
- Encrypted tokens are not touched. The vault key id and ciphertext are unchanged.
- A Facebook account with a known `connected_by_id` is owned by that user immediately. A user who relies on it must sign in as that user. This is the intended effect of the rule.
- A Facebook account with no `connected_by_id` needs its owner to reconnect the same Page through the official flow to claim it (section 6).

## 5. Before you run it

1. Take a database backup or a snapshot of the production Supabase project, and record its id.
2. Record the baseline counts (section 7, query A) and keep them.
3. Confirm `DATABASE_URL` points at the intended database. The migration runs as the migration role, not the app role.
4. Run it in a staging copy first. Run the test suite against that copy: `TEST_DATABASE_URL=... pytest`.
5. Confirm the migration head is `f4a5b6c7d8e9` with `alembic current` before and after.

## 6. Resolving unowned accounts

An account with `ownership_resolution_required = TRUE` and no owner:

- Does not appear in any member's account list, because the list shows only owned accounts.
- Cannot be selected for posts, scheduled, or published.
- Can be claimed by the user who completes the official OAuth flow for the same external account in that workspace. The callback records `account.ownership_claimed` in the audit log and clears the flag.
- Is never claimed by a workspace admin acting alone.

If the real owner does not reconnect, the account stays unowned. **There is no admin cleanup path yet.** Disconnect requires the owner, so nobody can disconnect an unowned account from the app. The row stays in the database and is harmless, because nothing can use it. Adding an audited owner-or-platform cleanup is a follow-up that needs a decision.

## 7. Verification queries

Run before and after. Adjust the schema name if needed.

```sql
-- A. Baseline counts (record before the migration)
SELECT platform, status, COUNT(*) AS accounts,
       COUNT(connected_by_id) AS with_connector_known
FROM social_accounts GROUP BY platform, status ORDER BY platform, status;

-- B. Facebook tokens still present (must match the baseline)
SELECT COUNT(*) FROM oauth_tokens t
JOIN social_accounts a ON a.id = t.social_account_id
WHERE a.platform = 'FACEBOOK';

-- C. After the migration: ownership summary
SELECT platform,
       COUNT(*) FILTER (WHERE owner_user_id IS NOT NULL) AS owned,
       COUNT(*) FILTER (WHERE ownership_resolution_required) AS needs_resolution,
       COUNT(*) FILTER (WHERE owner_user_id IS NULL AND NOT ownership_resolution_required) AS unexpected
FROM social_accounts GROUP BY platform;
-- "unexpected" must be 0.

-- D. The backfill copied only connected_by_id (no owner was filled in any other way)
SELECT COUNT(*) FROM social_accounts
WHERE owner_user_id IS NOT NULL AND owner_user_id IS DISTINCT FROM connected_by_id;
-- Expected 0.
```

## 8. Rollback

`alembic downgrade e3f4a5b6c7d8` reverses every step.

What the downgrade keeps:

- Accounts, tokens, and encrypted ciphertext.
- Status and history of every account.

What the downgrade removes:

- The `owner_user_id`, `account_type`, and `ownership_resolution_required` columns. Ownership information is lost. Keep the baseline query output.
- `content_versions.media_url` and `media_type`. Any Instagram media attached to post versions is lost.
- `publishing_jobs.provider_container_id`. Instagram container ids are lost, so a job in progress would create a new container if retried.
- `PROCESSING` attempt rows are changed to `TRANSIENT_ERROR` before the constraint is restored.
- The owner-scoped RLS policies are replaced with workspace-member policies.

Because of the lost columns, a downgrade is not a clean undo once Instagram posts exist. Restore from the backup in section 5 if you need the original data back.

## 9. Known limits

- Ownership is enforced in both the database (RLS and foreign key) and the backend. The migration cannot assign ownership for a row without a known connector. Those rows need the claim in section 6.
- `content_posts` remains visible to all workspace members (see `docs/MULTI_TENANT_ACCOUNTS.md`, section 4).
- Production has not been checked. The row counts in section 7 are the first thing to capture there.
