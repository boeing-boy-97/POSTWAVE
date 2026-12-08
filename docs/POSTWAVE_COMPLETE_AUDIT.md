# PostWave Complete Audit

Date: 2026-12-08 (UTC)
Branch: `arena/f163f3f0-post-ai`, from `main` at `2083243` (PR #26 merged).
Scope: Phase One of the multi-platform brief. This document records what exists, what is missing, and
what is broken or risky. It changes no product behaviour.

Note on the branch name: the brief asked for `feature/postwave-complete-social-automation`. The session
branch name is fixed, so this work stays on `arena/f163f3f0-post-ai`.

## 1. Baseline test results (recorded before any change)

| Suite | Result |
|---|---|
| Backend `pytest` (Postgres 16 via pgserver, RLS tests run as `postwave_app`) | 332 passed, 0 failed, 0 skipped |
| Backend `ruff check` (app, tests, migrations) | clean |
| Backend `mypy app` | 69 files, no issues |
| Frontend `npm test` (vitest) | 21 passed, 2 files |
| Frontend `npm run build` | passes |
| Frontend `tsc --noEmit` | passes |

The sandbox could not reach the production frontend or backend, so live behaviour is not verified.

## 2. Inventory against the brief

Legend: **Present** = implemented and tested. **Partial** = code exists but does not meet the brief.
**Missing** = no code.

### Authentication and workspaces
- Present: Firebase-backed sign-in with a server-side session (`backend/app/api/firebase_auth.py`,
  `google_auth.py`, `services/auth.py`). Workspace membership with roles owner, admin, editor, viewer.
- Partial: the Google "Continue with Google" option is hidden unless both Google variables are set.
  Password reset flow fixed in PR #25, not re-tested live.

### Social accounts and ownership (Phase Two)
- Present: per-user ownership of `social_accounts` (`owner_user_id`), RLS on `social_accounts`,
  `oauth_states`, and `publishing_jobs`. Single-use hashed OAuth state with expiry. Ownership-safe
  disconnect, reconnect, and publish-time revalidation. Covered by 21 ownership tests, 9 two-user RLS
  tests, and 12 tenancy tests.
- Partial: ownership of accounts whose connector is missing is set to "resolution required". Nobody
  can use those accounts until the true owner reconnects them. No delegated-access model exists yet.
- Missing: delegated permissions (the brief allows this only "if introduced").

### Platforms (Phase Three)

| Platform | Connector in code | Status |
|---|---|---|
| Facebook Pages | Yes, `integrations/meta/facebook.py` | Present. Text feed posts only, exactly one Page required. Image and video, scheduling, and reconnection are not implemented. |
| Instagram | Yes, `integrations/instagram/connector.py` | Present. Single image (JPEG) or single video (REELS). Carousels not implemented. Mock tests only. |
| YouTube | No | Missing. Google sign-in exists, but there is no YouTube Data API connector. |
| LinkedIn | No | Missing. |
| TikTok | No | Missing. |
| X | No | Missing. |
| Pinterest | Enum and DB value only (PR #26) | Missing connector. |
| Threads | Enum and DB value only (PR #26) | Missing connector. |
| Bluesky | Enum and DB value only | Missing connector. On hold by owner decision. |
| Mastodon | Enum and DB value only | Missing connector. On hold by owner decision. |

The brief's "Facebook Pages" and "Instagram" stages are partly done. The other eight are not started.

### Common connector architecture (Phase Four)
- Present: `integrations/base.py` defines a `Connector` contract with `CAPABILITIES`, `MEDIA_TYPES`,
  and unsupported operations that raise `UnsupportedCapability`. Error taxonomy: transient, rate
  limited, auth, rejected, pending, ambiguous. Registry in `integrations/registry.py`.
- Gap: the brief asks for a `backend/providers/` tree. The code uses `backend/app/integrations/`
  instead. This is a naming difference, not a missing feature. No connector provides analytics
  beyond the Facebook insights call.

### Connected-accounts dashboard (Phase Five)
- Present: connect, reconnect, disconnect, and status per account. Platforms the server reports as
  connectable are enabled. Others show "Not available yet". Instagram states are covered by
  frontend tests.
- Gap: no "Development only / Awaiting approval / Ready for production" state per provider. The
  server reports only connectable or not. The brief's status model needs an owner-side config view.
- Gap: the accounts UI lists only the eight enum platforms. Pinterest and Threads are not shown.

### Cloud media (Phase Six)
- Present: `services/media.py` uploads with a signed Cloudinary request. Validates MIME type
  (image or video) and size (25 MB). Without configuration it fails with `STORAGE_NOT_CONFIGURED`
  (HTTP 503). `api/library.py` has upload routes.
- Gap: no media library table that records ownership, metadata, thumbnails, or deletion. Media is
  attached to post versions only (`content_versions.media_url`). No video preview, no thumbnail
  generation, no media-selection UI beyond the composer's single media slot.
- Gap: the secret is only ever server-side, which is correct, but Cloudinary has never been verified
  with real credentials from this sandbox.

### Composer (Phase Seven)
- Present: caption, one optional image or video, multi-account selection with per-account
  eligibility, drafts, publish now, schedule.
- Gap: a single shared caption for all destinations. The brief requires per-platform captions and
  a preview per platform. Per-destination media validation exists on the backend
  (`_validate_targets`), but the UI shows one shared message.

### Scheduling and publishing (Phase Eight)
- Present: persistent `publishing_jobs`, one per destination. Worker process (`python -m
  app.workers`) with locking, idempotency keys, ambiguous-result reconciliation, retry with backoff,
  processing-state polling, and per-attempt records (`publishing_attempts`). Worker started as a
  separate always-on Render service (`render.yaml`).
- Gap: no exponential backoff tuning is documented. No dedicated "failed-job recovery" console.
  No per-platform rate-limit budget beyond the connector's `retry_after`.
- Gap: the worker has no health endpoint. Its liveness is only visible through logs. This is a
  deployment risk (see section 5).

### Post management (Phase Nine)
- Present: drafts, pending approval, approved, scheduled, publishing, published, failed, cancelled.
  Approvals with rejection. Calendar view. Post editing creates new versions.
- Gap: post duplication, deletion, and a publishing-history screen were not verified in this audit.
  Comments are present on the model (`models/content.py`) but no UI was checked.

### Automation rules (Phase Ten)
- Missing. No trigger, condition, action, or execution-history model exists. Notifications exist
  (`models/notifications.py`, `services/notifications.py`) for publish results and approvals. Expired
  connections and disconnected accounts are not notified automatically.

### Analytics (Phase Eleven)
- Present: `services/analytics.py` and `get_insights` on the Facebook connector. Metrics are returned
  as real provider data or empty.
- Gap: the brief's "actual zero / not supported / not authorized / not yet fetched / API error /
  temporarily unavailable" distinction is not modelled. Instagram insights are not implemented.

### Security (Phase Twelve)
- Present: encrypted tokens at rest (ciphertext bound to row id and key id, `ENCRYPTION_KEYS`),
  hashed single-use OAuth state, RLS, rate limits (`security/rate_limit.py`), safe error envelope,
  upload validation.
- Gap: there is no webhook signature verification, because no webhook is used yet. The brief lists it
  "where used", so this is not a defect today.
- Gap: audit logging exists (`services/audit.py`) but its coverage of token refresh and publishing
  was not checked end to end.

### Owner platform configuration (Phase Thirteen)
- Missing. No owner-only status page. Provider credentials are read from environment variables, which
  is the required approach, but the owner cannot see configured or missing state or the last
  verification time anywhere in the product.

### Usage and cost control (Phase Fourteen)
- Missing. No usage counters, plan limits, or plan model. Nothing is charged or limited by plan.

### Testing (Phase Fifteen)
- Present: 332 backend tests, including RLS and ownership, OAuth state failures, Instagram and Facebook
  flows with mocked HTTP (labelled as mock), and publishing retries.
- Gap: no end-to-end browser tests. The Playwright browser download failed in the sandbox, so no UI
  end-to-end run was possible.

### Deployment (Phase Sixteen)
- Present: `render.yaml` defines an API and a worker. Migrations run on API start. Health check path
  `/api/health`.
- Gap: see section 5.

## 3. Broken or unsafe findings

1. **`render.yaml` FIREBASE_PROJECT_ID** has both `value:` and `sync: false`. Render treats this as
   conflicting. Fix before the next Render deploy, otherwise the blueprint may fail to apply.
2. **`render.yaml` GOOGLE_CLIENT_SECRET** has no value and no `sync` line. Render should prompt for it,
   but this is undocumented. Set it explicitly to `sync: false` with a comment.
3. **Worker has no health check.** A stopped worker means scheduled posts silently stop. The brief
   requires worker health and recovery. Needs a heartbeat row or endpoint, and an alert.
4. **Legacy code** remains: `backend/src/`, `backend/prisma/`, `firestore.rules`, `firebase-*.json`,
   `security_spec.md`. None is imported by the current app. They are not removed here, as the
   earlier rule requires verification first.
5. **Docs drift.** `docs/MULTI_TENANT_ACCOUNTS.md` and `docs/INSTAGRAM_INTEGRATION.md` describe the
   current state. Several older docs (`POSTWAVE_FULL_AUDIT.md`, `POSTWAVE_PRODUCTION_AUDIT.md`,
   `REAL_WORLD_SETUP_GUIDE.md`) may conflict and need a status note.
6. **Stale callback example.** `backend/.env.example` line 52–55 shows `/api/auth/linkedin/callback`,
   which no route serves. LinkedIn is not implemented, so this is a documentation error. The Instagram
   example is already correct (`/api/oauth/instagram/callback`).
7. **Single shared caption** in the composer can publish identical text to platforms that have
   different limits. Backend validation rejects overlong text per destination, but the user only sees
   one message.

A shallow pattern search of tracked files (common key and token formats, PEM blocks) found no
credentials. A grep of backend logging calls for token, secret, and password names also found none.
This is not a full secret scan. A full scan is part of Stage 2.

## 4. Environment variables (current)

Backend and worker: `APP_ENV`, `DATABASE_URL`, `JWT_SECRET`, `ENCRYPTION_KEYS`,
`ENCRYPTION_ACTIVE_KEY_ID`, `FRONTEND_URL`, `PUBLIC_API_URL`, `META_APP_ID`, `META_APP_SECRET`,
`INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET`, `INSTAGRAM_REDIRECT_URI`, `GOOGLE_CLIENT_ID`,
`GOOGLE_CLIENT_SECRET`, `FIREBASE_PROJECT_ID`, `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`,
`CLOUDINARY_API_SECRET`, `INSTAGRAM_GRAPH_VERSION`, `OAUTH_STATE_TTL_SECONDS`, `JWT_EXPIRES_MINUTES`.

Not yet defined and needed by planned work: YouTube (Google OAuth client with the YouTube scopes),
LinkedIn, TikTok, X, Pinterest, Threads, Bluesky (client metadata), Mastodon (per-instance apps).

## 5. Deployment risks

- The Render worker is required for scheduled publishing. It is not monitored (see finding 3).
- Free Render instances sleep, so the blueprint specifies `starter` plans. Confirm the live plan.
- Supabase: `DATABASE_URL` should use the pooler, and the app role must stay `postwave_app`
  (NOBYPASSRLS). The RLS tests check this on the test database only. Verify the production role.
- Cloudinary: no live verification yet. Upload limits and video processing must be checked with real
  credentials before any media feature is called live.
- Vercel: no change in this audit. The frontend build passes.

## 6. Recommended stages

Each stage is a separate PR into `main`. Nothing is merged without owner approval.

1. **Stage 1 (this PR):** audit and baseline. Documentation only.
2. **Stage 2: safety fixes.** Render blueprint fixes (finding 1, 2), worker heartbeat and health
   (finding 3), secret scan, and status notes on older docs.
3. **Stage 3: provider contract and owner status.** Add the provider status model
   (not configured, awaiting approval, development only, ready for testing, ready for production,
   temporarily unavailable) and the owner-only configuration page. Secrets stay server-side.
4. **Stage 4: media library.** Ownership, metadata, deletion, selection, and per-destination media
   validation on top of the existing Cloudinary service.
5. **Stage 5: composer per-platform captions and preview.**
6. **Stage 6: platform connectors,** one PR each, in this order: Facebook media and scheduling
   completion, Instagram carousel and reconnect checks, YouTube, LinkedIn, X, TikTok, Pinterest,
   Threads. Bluesky and Mastodon remain on hold until the owner approves.
7. **Stage 7: automation rules,** usage limits and plan model, analytics status model.
8. **Stage 8: documentation set** listed in the brief, and the final implementation report.

Each connector stage needs owner-provided developer app credentials, callback configuration, and
provider app review where the provider requires it. Real provider verification is blocked until those
are in place.

## 7. Approval and external requirements

- Provider developer apps and approvals are required for every platform. The sandbox cannot create them.
- Live OAuth and publishing tests need authorized test accounts per platform. None are available here.
- Cloudinary credentials are needed for any media test against the real service.
- Owner decisions still open: Bluesky and Mastodon scope (on hold), whether delegated access is
  wanted, and the plan model for usage limits.

## 8. Stage 2 results (safety fixes)

Branch `arena/00e268ae-post-ai`. Changes made:

- **Worker heartbeat.** The publishing worker writes one `worker_heartbeats` row after each pass
  (migration `b8c9d0e1f2a3`). Rows from workers unseen for a day are pruned. A heartbeat failure is
  logged and never stops publishing.
- **`GET /api/health/worker`** returns `ok`, `stale`, or `missing`, with the seconds since the last
  heartbeat and the threshold (`WORKER_STALE_SECONDS`, default 120). It never returns worker ids.
  Monitor this endpoint from outside Render. An alert is not configured by this change.
- **Render blueprint.** `FIREBASE_PROJECT_ID` no longer has conflicting `value` and `sync` entries.
  `GOOGLE_CLIENT_SECRET` on the API service now has an explicit `sync: false`.
- **`backend/.env.example`.** The LinkedIn callback example now uses the `/api/oauth/` path. LinkedIn
  itself is still not implemented.
- **Older docs** (`POSTWAVE_FULL_AUDIT`, `POSTWAVE_PRODUCTION_AUDIT`, `REAL_WORLD_SETUP_GUIDE`,
  `LOGIN_DEPLOY_CHECKLIST`) now carry a status note that points to this document.
- **Secret scan.** `detect-secrets` on all tracked files (232 files). Findings reviewed by hand:
  - Firebase web `apiKey` values in `firebase-applet-config.json` and `frontend/src/lib/firebase.ts`.
    These identify the Firebase project and are public by design. Confirm that the Google Cloud key
    has HTTP-referrer restrictions.
  - A Google site-verification meta tag in `frontend/index.html`. Public.
  - Test fixtures, placeholder passwords, and example values in tests, scripts, and legacy `backend/src`.
  - No live server secret (provider app secret, Cloudinary secret, JWT key, encryption key) was found.
  - Limit: the scan covers the working tree only, not git history.
- **Frontend bundle.** Searched the production build for server secret names. None found.

Results on this branch: backend 340 passed (332 baseline + 8 worker and health tests), ruff and mypy
clean. Frontend 21/21, build passes, `tsc` passes.

Not done in Stage 2: a Render alert on the health endpoint, the worker's own Render health check (it
serves no HTTP), and a full history secret scan.

## 9. Stage 3 results (provider status and owner page)

- **Backend.** `GET /api/platform-owner/providers` for owners listed in `PLATFORM_OWNER_EMAILS`.
  Derived states: `NOT_IMPLEMENTED`, `NOT_CONFIGURED`, `NOT_REGISTERED`, `UNVERIFIED`, and declared
  review states from `PROVIDER_REVIEW_STATUS`. No secret values in the response.
- **Frontend.** "Provider Setup" tab, shown only when the server accepts the user as an owner. Uses the
  existing Badge and layout classes. No CSS files changed.
- **Not implemented:** connection test results and last-verification timestamps (both shown as "Not measured").
- **Docs:** `docs/PROVIDER_STATUS.md`. Environment variables added to `render.yaml` and `backend/.env.example`.
- **Tests (mock, no network):** 10 backend tests in `test_owner_status.py`. 3 frontend unit tests in
  `providerStatus.test.ts`.

## 10. Stage 4 results (media library)

- **Backend.** `media_assets` table with owner-only RLS (migration `c9d0e1f2a3b4`). Uploads are recorded per
  user and workspace. List and soft-delete endpoints. Post media must be the caller's own library file or a stock
  preset. Other URLs are refused, on create and on edit.
- **Frontend.** The upload call sends the workspace id. No new screen. No CSS changes.
- **Not done:** library picker in the composer, Cloudinary purge on delete, live Cloudinary verification.
- **Tests (mock):** 17 tests in `test_media_library.py`. Existing post tests now register an owned asset first.
- Details: `docs/MEDIA_LIBRARY.md`.
