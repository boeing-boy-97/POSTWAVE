# PostWave implementation report: user ownership and Instagram

Date: 2026-12-08. Base: `main` at `c7b67d2` (PR #23 merge).

Branch: the request asked for `feature/postwave-user-ownership-instagram`. The session is fixed to `arena/357ea399-post-ai`, so all work is on that branch. The name cannot be changed here.

## 1. Summary

| Area | Result |
|---|---|
| Per-user account ownership | Implemented. Enforced by RLS (owner-scoped policies) and by the backend (services, callback, worker). |
| Reconnect safety | An active account owned by another member is refused (409). Ownership moves only after the previous owner disconnected it or left, through an audited new OAuth connection. |
| Migration | `f4a5b6c7d8e9`. Adds ownership columns, backfills from `connected_by_id`, flags the rest for resolution. Round trip (downgrade and upgrade) tested. Not run against production. |
| RLS | Owner policies for accounts, OAuth states, and publishing jobs. Tokens inherit the account policy. Tested with two users. `content_posts` stays workspace-visible (known limit). |
| Instagram | Instagram API with Instagram Login. OAuth, identity check, token refresh, image and video publishing, polling, ambiguous-outcome handling. **Mock-tested only.** |
| Facebook Pages | Connector kept. One Page per authorization. Facebook and Instagram register independently. Covered by the existing tests. Not live-verified. |
| Frontend | Instagram connection states, reconnect, disconnect confirmation (existing), account type when returned, composer media and eligibility messages, not-configured notice. No CSS changes. |
| Docs | Four docs (listed in section 8). |

## 2. Commits on this branch

| Commit | Content |
|---|---|
| `ef651db` | Ownership model, migration, owner RLS, execution-time revalidation, two-user RLS and ownership tests. |
| `67aa2cc` | Instagram connector, Instagram tests, env docs (`.env.example`, `backend/.env.example`, `render.yaml`). |
| `550e366` | Frontend states and composer, unit tests (Vitest), `package.json` test script. |
| (this commit) | Documentation. |

## 3. Verification

Run locally on this branch. Environment: Python 3.11, local Postgres (pgserver), Node 22.

| Check | Result |
|---|---|
| `pytest` (backend, full suite) | **331 passed**, 0 failed, exit 0. Includes 55 Instagram tests, 21 ownership tests, 9 two-user RLS tests, and the migration round-trip test. |
| `ruff check app tests` | Passed. |
| `ruff format --check app tests` | Passed, 93 files. |
| `mypy app` | Passed, 69 source files. |
| Frontend typecheck (`tsc --noEmit`) | Passed. |
| Frontend unit tests (`npm test`, Vitest) | **17 passed**. Unit tests of message and eligibility helpers. No network. |
| Frontend build (`npm run build`) | Passed. |

Test categories and what they prove:

- **Ownership** (`test_account_ownership.py`): owner self-management, admin does not override, editor connect allowed and editor scheduling denied, viewer denied, cross-workspace isolation, callback claim and conflict, state reuse, execution-time owner revalidation, unowned accounts excluded.
- **Two-user RLS** (`test_rls_accounts.py`): user B cannot read A's accounts, tokens, states, or jobs. An admin cannot read or insert another member's account, job, or state. A removed owner loses access. No context sees nothing. Policies installed on the expected tables.
- **Instagram, mock** (`test_instagram.py`, labeled mock in the file): OAuth success path, invalid code, permission missing, personal account, provider outage, token refresh, container creation, polling, processing failure, publish failure, ambiguous publish not repeated, expired and revoked tokens, ownership removal, logs without tokens, encryption at rest, configuration both-or-neither.
- **Frontend unit** (`accountMessages.test.ts`): connection result copy, account type copy, media rules, eligibility before save.

## 4. Decisions made (review in the PR)

1. **Editors may connect accounts they own.** Connecting used to require owner or admin. Now editors can connect (`Role.WRITERS`). This is a permission change. An editor still cannot approve, schedule, or publish, because those need approver roles.
2. **Reassignment after disconnect or departure.** If the previous owner disconnected the account, or left the workspace, another member can take it through a new OAuth connection. The change is audited. An active account is never moved silently. Confirm this rule.
3. **Instagram uses Instagram Login**, not Facebook Login. Reasons in `docs/INSTAGRAM_INTEGRATION.md` section 1.
4. **Ambiguous publish goes to review, never retried automatically.** A timeout, server error, or success response with no id on `media_publish` is not repeated, because the earlier request may have succeeded.
5. **Unowned migration rows are not assigned to admins.** They wait for their real owner to claim them through OAuth.
6. **Composer defaults.** Only connected accounts are selected by default. Accounts that need reconnecting cannot be selected. The default preview image is no longer sent as media. Media is sent only when the user uploads one or picks one from the gallery.
7. **Preset gallery images are not used for Instagram.** They are not `.jpg` URLs, so the server refuses them and the composer says why.

## 5. Not verified

These are not claimed to work.

- **Live Instagram OAuth.** No Meta app credentials or test Instagram account were available. The connector follows Meta's documented endpoints and fields. The real responses are unchecked.
- **Live Instagram publishing** of images or video, and the real container status values.
- **Live Facebook Pages** connection and publishing. The existing Facebook code was refactored only to share the error parser. Existing tests pass.
- **Browser behavior** of the Accounts page and the composer with real data. Built and type-checked, not clicked through.
- **Production database.** The migration has not run there. The host and state are unconfirmed.
- **Meta rate-limit behavior.** PostWave does not check `content_publishing_limit` before publishing.
- **Cloudinary.** Uploads need Cloudinary credentials. Without them, uploads return the "storage not configured" response, so media for Instagram cannot be provided in this environment.

## 6. Requirements not yet done

- **Privacy policy and data deletion pages.** Meta requires both for a live app. They do not exist in this repo and need to be written and published. No placeholder URLs were added.
- **Meta app setup and App Review.** Manual steps in `docs/INSTAGRAM_INTEGRATION.md` section 8.
- **Carousels and stories** for Instagram are not implemented.
- **Owner cleanup for unowned accounts.** There is no in-app path yet (see `docs/USER_OWNERSHIP_MIGRATION.md` section 6).
- **Private drafts within a workspace.** `content_posts` is visible to all members (see `docs/MULTI_TENANT_ACCOUNTS.md` section 4).
- **Processing timeout.** After `PROCESSING_TIMEOUT`, publishing again creates a new job. This has not been verified against a real container, and it needs review.

## 7. Environment and configuration

Added to `.env.example`, `backend/.env.example`, and `render.yaml`. All values are empty placeholders. No value was written to Render.

- `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET` (both or neither), `INSTAGRAM_GRAPH_VERSION` (default `v27.0`), `INSTAGRAM_REDIRECT_URI` (optional).
- `render.yaml` declares them with `sync: false` for the web service and the worker. Existing production values are not overwritten.
- `backend/.env.example` previously showed placeholder values and a redirect path that does not exist (`/api/auth/instagram/callback`). It now uses empty values and the real callback path, `/api/oauth/instagram/callback`.

## 8. Documentation

| File | Status |
|---|---|
| `docs/MULTI_TENANT_ACCOUNTS.md` | Updated. Per-user ownership model, reconnect rules, RLS table, known limits, platform status. |
| `docs/INSTAGRAM_INTEGRATION.md` | New. API choice, endpoints, permissions, media and caption rules, publish flow, error mapping, configuration, Meta setup, approval checklist, test coverage, not-verified list. |
| `docs/USER_OWNERSHIP_MIGRATION.md` | New. Schema before and after, backfill rules, Facebook preservation, pre-run steps, resolution of unowned accounts, verification queries, rollback and what it loses. |
| `docs/POSTWAVE_IMPLEMENTATION_REPORT.md` | This file. |

## 9. Open items outside this PR

- Auth0 integration is still pending a decision from the user.
- Production login is unverified until `scripts/smoke_auth.sh` is run against production with a test account.
- The backend host for production is `post-ai-kuip.onrender.com`. The other Render host name in older notes is not production.

## 10. Merge status

This PR is open against `main` and **has not been merged**. Merging needs explicit approval.
