> **Status note (2026-12-08):** this document may describe an earlier state. For the current audit,
> see `docs/POSTWAVE_COMPLETE_AUDIT.md`. Statements about the publishing worker, Render blueprint,
> and platform support may be out of date.

# PostWave Full Audit

Date: 2026-12-08. Branch: `arena/ff5f4a3c-post-ai` (from `main` at `ea073ee`).

## Scope and method

- Code inspected by search and reading: `frontend/src` (pages and components as listed), `backend/app` (API routes, integrations, publishing, services, models references), `backend/src` and `backend/prisma` (legacy), `Dockerfile`, `render.yaml`, `vercel.json`, `package.json` files, and the `docs/` folder.
- Tests run in this pass: backend pytest (last full run exit 0 in the previous PR), ruff, mypy, frontend `tsc --noEmit`, frontend `npm run build`.
- **Not done in this pass:** browser testing of any screen, end-to-end tests, production health checks (earlier `fetch` attempts to the production API failed), per-platform OAuth tests with real accounts, load tests, and dependency vulnerability scans.

Each finding is marked **Verified** (seen in code or a tool run) or **Unverified** (suspected, not tested).

## Findings

### Critical

None confirmed in this pass that would expose data or allow unauthorized access. This is not a security sign-off. Dependency scans, authorization tests on every route, and penetration-style tests were not run.

### High

| ID | Finding | Evidence | Status |
|---|---|---|---|
| H1 | Only Facebook Pages has a connector. Instagram, LinkedIn, YouTube, TikTok, X, Bluesky, Mastodon, and Pinterest cannot connect. | `backend/app/integrations/meta/setup.py` registers only FACEBOOK. `/api/platforms` returns `connectable` with only that entry. | Verified |
| H2 | Connect buttons were replaced by a non-clickable badge for unavailable platforms in the previous PR. This went against the brief. | Previous PR #20 diff in `AccountsView.tsx`. | Verified and fixed in this branch: each platform now shows a Connect button, or a disabled "Not configured" button. |
| H3 | No API rate limiting on auth, OAuth, or publish endpoints. | Search of `backend/app` for rate limiting found only error enum values. | Verified |
| H4 | No frontend automated tests. No `test` script in `frontend/package.json` or the root `package.json`. | `package.json` scripts inspected. | Verified |
| H5 | Media is not attached to posts. The frontend maps `mediaUrls` to an empty array always. Media upload also returns `STORAGE_NOT_CONFIGURED` when Cloudinary is not set. | `frontend/src/lib/api.ts` `mapPost`. `backend/app/services/media.py`. | Verified |
| H6 | Analytics covers Facebook follower counts only. Engagement metrics are unavailable for every platform. | Memory of Phase 4 design; `/api/analytics` shape in `api.ts`. | Verified by design, not by a live test |
| H7 | Notifications exist in the backend (`/notifications` routes) but no frontend screen uses them. | `grep notifications frontend/src` returned no results. | Verified |
| H8 | Duplicate backend stacks exist. The deployed FastAPI service is documented, but `backend/src` (Express) and `backend/prisma` are still in the repo and their routes may confuse maintainers. | Directory listing. `Dockerfile` runs FastAPI. | Verified. Whether any Express code is reachable in production: Unverified. |

### Medium

| ID | Finding | Evidence | Status |
|---|---|---|---|
| M1 | Platform identifiers do not match across modules. `TWITTER`, `THREADS`, and `TELEGRAM` appear in `library.py` and `ai.py`. The backend `Platform` enum has `X`, `BLUESKY`, `MASTODON`, `TIKTOK`, but not `TWITTER`, `THREADS`, `TELEGRAM`, or `PINTEREST`. | `grep` results. | Verified |
| M2 | Approval workflow: backend supports submit, approve, reject, and withdraw. The frontend exposes submit and approve only. No reject or comment UI. | `api.ts` exports `submitPost`, `approvePost`. No reject call. | Verified |
| M3 | Per-destination publish status is not returned by the API. The UI cannot show which platform succeeded. | `api.ts` comment "Per-target delivery status is not exposed on the post yet". | Verified |
| M4 | `frontend/src` uses `any` widely for API data. Response shapes are not checked at runtime. | Pervasive `any` in components. | Verified |
| M5 | Password reset calls `fetch('/api/auth/reset-password')` directly, bypassing the shared error handling in `api.ts`. | `AuthPage.tsx` around line 161. | Verified |
| M6 | Legacy Firestore rules and Firebase JSON files remain at the repo root. Their relation to the active Firebase auth is not documented. | Root listing: `firestore.rules`, `firebase-*.json`. | Verified |
| M7 | Automation center, calendar drag-and-drop, post duplication, and media library are absent. | Searches for `automation`, `draggable`, `duplicate` returned no results. | Verified |
| M8 | Sidebar showed fake status text and an "Alex Vance" placeholder name. Fixed in PR #20. | `Sidebar.tsx` diff. | Verified and fixed |

### Low

| ID | Finding | Status |
|---|---|---|
| L1 | Brand Memory, Campaign Studio, and Templates have large components with mixed styling. Not refactored. | Verified |
| L2 | The accounts API returns `connected_at`, but the frontend mapper drops it. | Verified |
| L3 | The composer's per-platform character limit falls back to 3000 for unknown platforms. | Verified |
| L4 | `frontend/public` has a Search Console verification file. This is intended and must stay. | Verified |

## What was changed in this pass

- H2 fixed: Connect button restored on every platform, with "Not configured" when the server cannot connect it.
- Research document `docs/POSTWAVE_RESEARCH.md` created, with sources for TikTok, Instagram, and X. Other platforms not verified.

## Not verified and not fixed

- Live OAuth for any platform (requires credentials and approvals).
- Production health and readiness checks.
- Browser-level behavior of every button.
- Security testing beyond code search.
