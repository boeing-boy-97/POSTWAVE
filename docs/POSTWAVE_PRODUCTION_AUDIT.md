> **Status note (2026-12-08):** this document may describe an earlier state. For the current audit,
> see `docs/POSTWAVE_COMPLETE_AUDIT.md`. Statements about the publishing worker, Render blueprint,
> and platform support may be out of date.

# PostWave Production Audit

Date: 2026-12-08. Branch: `arena/07da37ee-post-ai` (from `main` at `3ed96ed`).

This audit covers what could be checked from the repository and the sandbox. Live production (browser, Render, Supabase) could not be checked from here. Those items are marked **Not verified** and are listed in section 11.

## 1. Architecture (verified from repository files)

| Part | What runs production | Evidence |
|---|---|---|
| Frontend | React and Vite SPA on Vercel, project `postewave`, root `frontend/` | `frontend/vercel.json`, `VERCEL_DEPLOYMENT_GUIDE.md` |
| API | FastAPI (Python 3.11) on Render, service `postwave-ai-backend` in `render.yaml` (the live service is reported as `post-ai-kuip`) | `Dockerfile` runs `alembic upgrade head && uvicorn app.main:app`. `render.yaml`. |
| Worker | Same image, `python -m app.workers`, always-on Render background worker | `render.yaml`, `backend/app/workers` |
| Database | PostgreSQL through SQLAlchemy and psycopg. `DATABASE_URL` may point at a Supabase pooler. The repository does not name the host. | `render.yaml` comment; `backend/app/core/config.py` (PostgreSQL only) |
| Auth | Firebase ID tokens verified on the backend, exchanged for an app session token (HS256 JWT). Email and password, and Google through Firebase. | `backend/app/api/firebase_auth.py`, `frontend/src/lib/AuthContext.tsx` |
| Media | Cloudinary, only when configured. Without it uploads return `STORAGE_NOT_CONFIGURED`. | `backend/app/services/media.py` |
| AI | OpenAI when `OPENAI_API_KEY` is set. Otherwise labelled template output. | `backend/app/services/ai.py` |
| Legacy | Express and Prisma under `backend/src` and `backend/prisma`, and `firestore.rules`. Not referenced by any deploy file. | Section 3. |

## 2. Existing working features (verified by code and the last full test run)

- Login and sign-up through Firebase, with password reset and Google through Firebase. Backend exchange tests pass.
- Facebook Pages connector: OAuth start and callback, token encryption, publishing with provider confirmation before a post is marked published. Registered only when `META_APP_ID` and `META_APP_SECRET` are set.
- Post workflow in the backend: draft, submit, approve, schedule, publish now, cancel, reschedule, withdraw, reject. State transitions are tested.
- Publishing worker: jobs in PostgreSQL with leases, retries, and reconciliation. Survives restarts because state is in the database.
- Notifications routes exist in the backend (`/notifications`).
- Analytics: Facebook follower counts only. Missing metrics are stored as unavailable, not zero.
- Backend tests: the full pytest suite exits 0 (about 162 tests; counted from pytest progress output). Ruff check and format clean. Mypy clean on 66 source files.

## 3. Express and FastAPI: which is used

Conclusion: FastAPI is the only production backend. Express is legacy.

Evidence:
- `Dockerfile` builds only the Python image and the Vite frontend. It does not build or start `backend/src`.
- `render.yaml` starts only `uvicorn app.main:app` and `python -m app.workers`.
- `vercel.json` and `frontend/vercel.json` rewrite `/api/*` to the Render FastAPI host. No Express host is referenced.
- The frontend calls only `/api/...` paths that FastAPI serves (`frontend/src/lib/api.ts`).

Decision: **Express is not deleted in this pass.** The brief requires verifying all production dependencies before removal. Verified above, but a removal changes `backend/package*.json`, `backend/prisma`, and the `bun.lock` at the root. That should be a separate reviewed change. Recommendation: remove it in a follow-up PR after the owner confirms no other environment (for example a local development setup) depends on it.

## 4. Findings

Classification: Critical, High, Medium, Low.

### Critical

None confirmed in this pass. This is not a security sign-off. No penetration test, dependency vulnerability scan (`pip-audit`, `npm audit`), or authorization test per route was run.

### High

| ID | Finding | Status |
|---|---|---|
| H1 | No API rate limiting existed on auth, OAuth, publishing, upload, or AI routes. | **Fixed in this branch.** Fixed-window limiter per client IP, stricter for sensitive routes, 429 with `Retry-After` and the standard error body. Tested. Process-local: must move to a shared store before running more than one web instance. |
| H2 | No security headers were sent by the API (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, HSTS). | **Fixed in this branch.** HSTS is sent only when `APP_ENV=production`. Tested. CSP is deliberately not added (see M4). |
| H3 | Cloudinary is not configured in production (verified in the repository only). Media library cannot store or serve files. | Open. Needs `CLOUDINARY_*` values in Render. |
| H4 | Media is not attached to posts. Frontend maps `mediaUrls` to an empty array. | Open. |
| H5 | Only Facebook Pages has a connector. Instagram and other platforms show "Not configured". | Open. Needs Meta app configuration and review for Instagram. |
| H6 | No frontend automated tests. No `test` script in `frontend/package.json`. | Open. |
| H7 | No end-to-end tests. | Open. |

### Medium

| ID | Finding | Status |
|---|---|---|
| M1 | Row Level Security on Supabase cannot be verified from the repository. The backend connects with a database role, and ownership is enforced in application code. `backend/tests/test_isolation.py` and `test_rls.py` test the application layer. | Not verified against the live database. |
| M2 | Two `.env.example` files: root and `backend/`. They can drift. | Open. Recommend one source. Values were not checked in this pass. |
| M3 | Platform identifiers differ across modules: `TWITTER`, `THREADS`, and `TELEGRAM` appear in `library.py` and `ai.py`, but not in the backend `Platform` enum (which has `X`, `TIKTOK`, `BLUESKY`, `MASTODON`). | Open. |
| M4 | No Content-Security-Policy. The SPA is served by the same process. A strict CSP can break Firebase and Google sign-in scripts. | Open. Needs a browser test before adding. |
| M5 | Approval workflow: backend supports reject and withdraw. The frontend exposes submit and approve only. | Open. |
| M6 | Per-destination publish status is not returned by the API. | Open. |
| M7 | Password reset in `AuthPage.tsx` calls `fetch('/api/auth/reset-password')` directly, bypassing shared error handling. | Open. |
| M8 | Firestore files (`firestore.rules`, `firebase-*.json`) remain at the root. The current app uses Postgres, not Firestore. | Open. Remove after confirming no use. |
| M9 | Rate limit storage is process-local (see H1). | Open until a shared store exists. |

### Low

| ID | Finding | Status |
|---|---|---|
| L1 | Frontend uses `any` widely for API data. | Open. |
| L2 | `connected_at` from the accounts API is not mapped in the frontend. | Open. |
| L3 | Analytics, notifications, approvals, automation, drag-and-drop calendar, and post duplication are absent or partial. Listed in section 6. | Open. |

## 5. Security measures in place (verified by code)

- CORS: a single allowed origin (`FRONTEND_URL`), credentials disabled, methods and headers restricted.
- Error bodies use a stable shape and do not include stack traces.
- Production refuses placeholder JWT and encryption secrets (`backend/app/core/config.py`).
- API docs and OpenAPI are disabled in production.
- OAuth tokens encrypted at rest with versioned keys.
- Backend verifies Firebase ID tokens (issuer, audience, expiry, signature) before issuing a session.

## 6. Feature status against the brief

| Brief item | Status |
|---|---|
| Instagram connector | Not started. Blocked on Meta app credentials and review. |
| Cloudinary media library | Not started. Blocked on Cloudinary credentials. |
| Post and media persistence | Partial (posts persist; media does not attach). |
| Approval workflow (full) | Partial (backend has more than the UI). |
| Notifications (UI and generation of all listed events) | Partial (backend routes only). |
| Analytics beyond Facebook followers | Not started. |
| Calendar drag-and-drop | Not started. |
| Post duplication | Not started. |
| Automation rules | Not started. |
| Additional connectors | Not started. |
| Frontend tests, E2E tests | Not started. |
| Rate limiting and security headers | **Done in this branch, tested.** |
| Express removal | Deferred. Verified unused in deploy. |

## 7. Database

- Schema and migrations: Alembic, head revision in `backend/migrations`. Migrations run on each web start (`alembic upgrade head`). This is safe for additive changes. No migration was added in this pass.
- No existing data was modified or deleted in this pass. No migration ran against any database outside the test database.

## 8. Deployment

- Frontend and backend deploy from GitHub through Vercel and Render. This pass did not deploy anything.
- Last verified production state (from the previous PR cycle): Vercel production deployment of `504febc` was READY and aliased to `postewave.vercel.app`. Render health was not verified from the sandbox.
- Render web service must stay on one instance until the rate-limit store is shared (H1, M9).

## 9. Unused or duplicate code

- `backend/src`, `backend/prisma`, `backend/package*.json`, root `bun.lock`: legacy Express and Prisma. Not deployed. Kept for now.
- `firestore.rules`, `firestore.rules.test.ts`, `firebase-blueprint.json`: Firestore-era files. Kept pending removal (M8).
- Two `.env.example` files (M2).

## 10. Implementation plan (remaining)

1. Confirm the production Supabase project, RLS policies, and migration state with the owner. Required before any schema change.
2. Cloudinary: signed upload endpoint, media table with owner and foreign keys, RLS, library UI, post attachment. Needs credentials.
3. Instagram connector using Meta's documented Instagram Login or Facebook Login flow. Needs Meta app, permissions, and an eligible test account.
4. Approval workflow UI (reject, comments, history).
5. Notifications UI and event generation.
6. Frontend tests (Vitest and React Testing Library), then Playwright E2E against a staging deployment.
7. Shared rate-limit store before scaling the web service.
8. Remove legacy Express and Firestore files after confirmation.

## 11. Risks and dependencies

- **External approvals:** Meta app review for Instagram and Facebook publishing permissions. Platform developer approval for each other connector. TikTok's audit restricts unaudited posts to private accounts.
- **Credentials:** Cloudinary API key and secret. Meta app ID and secret for Instagram. Owner must add them in Render. The sandbox does not have them.
- **Not verified from this environment:** live Vercel and Render health, Supabase schema and RLS, browser behavior. The sandbox could not reach the production endpoints in earlier attempts.
- **Rate limiter:** process-local. Correct for one instance only.
