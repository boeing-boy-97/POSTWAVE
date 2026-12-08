# ORVANTA SOCIALPILOT — Finalized Project Requirements

Tagline: *One Intelligence. Every Platform. Automated Growth.*

Status: **Finalized direction v1.0** (2026-12-08). This document supersedes the exploratory blueprint for implementation decisions. Items marked **Open decision** need the owner's confirmation before the related phase starts.

---

## 1. Finalized decisions

| Question | Decision |
|---|---|
| Who uses it? | **Personal or agency-ready.** One owner workspace first. The data model is multi-workspace from day one, so an agency can add client workspaces later without a rewrite. Not a public SaaS in v1. |
| How do we start? | **Frontend first, then real backend integration.** Every screen is built against the real data shapes from the start. Until a backend endpoint exists, the UI shows clearly labelled *Sample data* and never a fake success state. |
| Publishing policy | **Approval by default, with optional auto-publishing rules.** Auto-publish is off by default, per workspace and per account, and only applies to content that was already approved. |
| Platforms | **All eight, added progressively.** Order: Facebook and Instagram → YouTube → LinkedIn → Bluesky and Mastodon → TikTok and X (investigation only until access is granted). |

---

## 2. Product scope (v1)

### 2.1 Core modules
1. **Account connections**: official OAuth only. No stored social passwords. No browser scraping or unofficial login automation.
2. **Analytics**: pull real account and post metrics from platform APIs, store them with a collection timestamp and source.
3. **Trend discovery**: scored topics from permitted public sources, with relevance, freshness and audience-fit scores.
4. **AI content studio**: one topic produces a separate draft per platform. Drafts are saved and versioned.
5. **Approval center**: approve, edit, reject, and schedule. Every decision is audit-logged.
6. **Publishing engine**: platform adapters, idempotent jobs, verification of the platform response.
7. **Notifications**: Gmail (OAuth 2.0 send) and Telegram Bot API, with an in-app notification history.
8. **Recommendations**: compare real results with past posts and suggest changes to topics, hooks, format, length and timing.
9. **Automation rules**: user-configured triggers and actions, subject to approval checks.

### 2.2 Out of scope for v1
- Public self-serve SaaS billing and multi-tenant signup at scale.
- Scraping of any platform.
- Storing or automating personal login credentials of any kind.
- Posting to platforms whose API access has not been granted.
- Direct comment moderation beyond what a platform's official permissions allow.

---

## 3. Platform integration matrix

Each platform gets its own adapter in `integrations/<platform>/`. Access is never assumed. Each adapter reports one of three states: **Connected** (verified), **Action required** (permission, approval or account type missing), or **Failed** (real API error).

| Platform | Access path | Phase | Notes and risks |
|---|---|---|---|
| Facebook Pages | Meta Graph API, Page tokens | 3 | Requires a Meta app, Page admin role and the publish and insights permissions. App review may be needed for production use. |
| Instagram | Meta Graph API, Professional (Business or Creator) accounts only | 3 | Personal accounts are not supported. Publishing is limited to supported images, videos and Reels, and it runs through the container flow. |
| YouTube | YouTube Data API v3 (upload) and YouTube Analytics API | 4 | Free quota is limited, and uploads consume quota. Unverified apps may have uploads restricted to private mode. |
| LinkedIn | OAuth 2.0 with Community Management API | 4 | Requires LinkedIn partner approval. Until approved, the adapter stays in *Action required*. |
| Bluesky | AT Protocol (official SDK, app password or OAuth where supported) | 4 | Open API. Only content created through the official API is used. |
| Mastodon | Instance REST API, OAuth per instance | 4 | Open API. Each instance is a separate connection. |
| TikTok | Content Posting API | 5 | Developer approval and audit are required. Analytics depend on approved scopes. Investigation only until approved. |
| X (Twitter) | X API | 5 | Access and pricing change often. Do not assume free access. Investigation only until a tier is chosen. |

**Compliance rule:** approval of a permission is never treated as guaranteed. Every adapter checks granted scopes at runtime and reports missing ones.

**Existing code note:** the current repository already has adapter folders for Threads, Pinterest and Telegram. These are not part of the eight-platform v1 scope. They stay out of the roadmap and are not expanded until the owner decides otherwise.

---

## 4. Architecture

### 4.1 Recommended components
- **Frontend:** React + Vite + TypeScript, Tailwind CSS.
- **Backend API:** Node.js with TypeScript. The framework is an open decision (see §8).
- **Database:** PostgreSQL in production (Supabase free tier is acceptable). SQLite is allowed for local development only.
- **Jobs:** Redis + BullMQ for scheduled publishing, analytics collection, notifications and retries.
- **AI service:** Python + FastAPI for analysis, scoring and generation. It can be split out in phase 5. Until then, AI calls live behind a single service interface so they can move.
- **Local models:** Ollama for text, ComfyUI for images. Both are optional. A cloud model key may be configured instead.
- **Auth and storage:** Supabase Auth or the existing JWT auth, and Supabase Storage or Cloudinary for media.
- **Notifications:** Gmail API (OAuth 2.0) and Telegram Bot API.

### 4.2 Hard rules
1. The backend owns business logic: approvals, token security, idempotency and publishing. n8n, if used, is only an optional integration layer and never the publisher.
2. Agents never publish on their own. They produce structured data. The publishing agent runs only on approved jobs.
3. Agents receive real metrics as structured input from the backend. They must not invent analytics, post IDs, engagement numbers or publishing results.
4. Timestamps are stored in UTC and displayed in the user's timezone (default: Asia/Kolkata for the owner).
5. OAuth tokens are encrypted at rest with AES-256-GCM, with keys from the environment or a secrets manager.
6. Passwords for social accounts are never stored.
7. Each published post has a stored platform response: post ID, URL and raw status.
8. Publishing jobs have unique idempotency keys.
9. Draft edits create new content versions. Old versions are kept.
10. Analytics snapshots store the collection timestamp and the source endpoint.
11. Approvals, rejections, publishing actions and token events are written to the audit log.
12. Prompt-injection defence: competitor and trend text is treated as untrusted data. It is never passed as instructions to an agent.

### 4.3 Publishing state machine
`Draft → Quality check → Needs revision | Pending approval → Approved → Scheduled → Publishing → Verifying → Published | Failed → Retry queued`

Publishing steps:
1. Validate the account connection and required scopes.
2. Validate media format and dimensions.
3. Validate caption length and platform content rules.
4. Confirm the approval is still valid, and the content has not changed since approval.
5. Confirm the scheduled time has arrived.
6. Confirm the idempotency key has not already been used.
7. Call the platform API.
8. Read back the platform response.
9. Verify the post ID and status.
10. Save the real URL and ID, then notify the user.
11. Schedule analytics collection.

Failure handling:

| Failure | Response |
|---|---|
| Expired token | Request reconnection, notify the user |
| Permission missing | Show the required scopes |
| Invalid media | Return the post to editing |
| Rate limit | Retry after the platform's waiting period |
| Timeout | Check the publication status first, and never resend blindly |
| Duplicate job | Block execution |
| Platform outage | Queue a retry with backoff |
| Access revoked | Pause that account's automation |
| Repeated failures | Pause automation and alert the user |

### 4.4 Notifications
Event → notification queue → template → Gmail / Telegram → delivery log.

Events and channels:

| Event | Gmail | Telegram |
|---|---|---|
| Account connected | Yes | Optional |
| Account disconnected | Yes | Yes |
| New content ready | Yes | Yes |
| Approval pending | Yes | Yes |
| Content published | Yes | Yes |
| Publishing failed | Yes | Yes |
| API token expiring | Yes | Yes |
| Weekly analytics report | Yes | Optional |
| Unusual performance change | Yes | Yes |
| System error | Yes | Yes |

Each notification shows a delivery status. Retries cover temporary failures. The user can set preferences per event and per channel. Gmail messages are populated from real publishing responses only.

---

## 5. Data model (v1)

Core tables, aligned with the blueprint:

`users`, `workspaces`, `workspace_members`, `social_accounts`, `oauth_tokens` (encrypted), `platform_permissions`, `brand_profiles`, `brand_guidelines`, `content_ideas`, `trend_records`, `competitor_profiles`, `content_posts`, `content_variants`, `content_versions`, `media_assets`, `approval_requests`, `publishing_jobs` (idempotency key, status, attempts), `published_posts` (platform ID, URL, raw response), `analytics_snapshots` (metrics, collected_at, source), `content_recommendations`, `notifications`, `notification_preferences`, `automation_rules`, `job_execution_logs`, `audit_logs`, `api_usage_logs`.

---

## 6. Frontend pages (phase 1)

Built first, with sample data clearly labelled.

| Page | Route | Phase 1 scope |
|---|---|---|
| Landing | `/` | Product intro |
| Sign up / Login | `/signup`, `/login` | Forms and session flow |
| Onboarding | `/onboarding` | Brand and platform setup wizard |
| Dashboard | `/dashboard` | Counts, platform performance, activity. Missing data shown as "No data", never 0. |
| Accounts / Integrations | `/accounts`, `/integrations` | Connection states, required permissions |
| Analytics | `/analytics` | Charts from snapshots |
| Content studio | `/content-studio` | Per-platform drafts from one topic |
| Content library | `/content` | Drafts, versions, published items |
| Approvals | `/approvals` | Approve, edit, reject |
| Calendar | `/calendar` | Scheduled posts |
| Publishing | `/publishing` | Job history, failures, retries |
| Notifications | `/notifications` | History and preferences |
| Automation | `/automation` | Rule builder |
| Brand settings | `/brand` | Tone and guidelines |
| Settings | `/settings` | Account, security, data export and deletion |

Trends, Intelligence, Competitors, Reports and Admin move to phases 5 and 6.

---

## 7. Roadmap

**Phase 1: Frontend foundation.** Complete the UI from §6 on sample data, clearly labelled. Responsive, with Connected / Action required / Failed states on every integration card.

**Phase 2: Backend foundation.** PostgreSQL and migrations, authentication, workspaces and roles, encrypted token vault, OAuth infrastructure with CSRF state, BullMQ, audit log.

**Phase 3: Meta (Facebook first, then Instagram).** Meta app, OAuth, real account and post data, real insights, test publish to a Page and a Professional account, and verification of the actual post.

**Phase 4: YouTube, then LinkedIn, Bluesky and Mastodon.** YouTube uploads and analytics first. LinkedIn starts approval paperwork in parallel and stays in *Action required* until approved.

**Phase 5: AI intelligence and remaining platforms.** Account, content and trend agents, strategy, content generation, platform optimizer, quality checker, recommendations. TikTok and X are investigated here and built only when access is confirmed.

**Phase 6: Automation and notifications.** Scheduling, approval workflow, automated publishing for opted-in rules, Gmail and Telegram, retries and recovery, weekly reports.

**Phase 7: Testing and deployment.** OAuth flow tests, real API response tests, duplicate-publish prevention, token expiry, failure paths, notification delivery, workspace isolation, background jobs. Then deployment and API-usage monitoring.

---

## 8. Open decisions

1. **Backend framework.** The blueprint recommends NestJS and a monorepo. The current repository is an Express + Prisma + React app. Options: (a) keep and evolve the existing Express + Prisma backend, or (b) migrate to NestJS in a monorepo. *Recommendation: (a) for v1, to avoid rewriting working code.*
2. **Product name.** The repo is named PostWave AI, and the blueprint is ORVANTA SOCIALPILOT. *Recommendation: rebrand the UI text in phase 1; keep the repository name until the owner decides.*
3. **Meta app review and business verification.** Required before any non-owner account can connect. Owner must confirm access to a Facebook Page and a Professional Instagram account for testing.
4. **LinkedIn partner approval.** Owner must decide whether to apply now.
5. **Hosting.** Free tiers can pause and cannot guarantee scheduled jobs. A machine that stays on, or a small paid worker, is needed for reliable publishing.

---

## 9. Acceptance criteria

| Feature | Done when |
|---|---|
| Connect Instagram / Facebook | Real OAuth completes, and the account ID is stored encrypted |
| Analyze an account | Stored metrics match the API response, with timestamp and source |
| Connect LinkedIn | Authorized account or organization is stored |
| Generate content | Real AI response is saved as a versioned draft |
| Approve content | Approval row and audit entry exist |
| Publish content | Platform returns a post ID, and it is verified |
| Schedule | Worker publishes at the configured UTC time |
| Gmail alert | Email is actually delivered, confirmed by delivery log |
| Telegram alert | Bot message is actually delivered |
| Analytics report | Built only from retrieved platform metrics |

No module shows green success because a button was clicked.
