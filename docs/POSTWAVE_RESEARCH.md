# PostWave Research: Competitors, Platform APIs, and Recommended Scope

Status: research notes, 2026-12-08. Each platform claim lists its source. Where a source is a third-party summary and not the official developer page, the entry says so. Re-verify against the official developer documentation before building or submitting an app review.

## 1. Scope of this research

- Competitors (Buffer, Hootsuite, Later, SocialBee, Sprout Social, Metricool): **not researched in depth in this pass.** The feature table below lists categories only. It is a planning checklist, not a verified comparison. Verify each vendor's current feature page before using it in marketing or product decisions.
- Platform APIs: spot-checked for the three constraints that most affect the design (TikTok unaudited clients, Instagram publishing limits, X pricing). The other platforms (LinkedIn, YouTube, Pinterest, Bluesky, Mastodon, Facebook Pages) were **not verified in this pass**. Their entries below list what must be checked, not what was found.

## 2. Competitor categories (unverified checklist)

| Category | What a scheduler is expected to offer | PostWave today |
|---|---|---|
| Account connections (OAuth) | Per-platform connect, reconnect on expiry | Partial. Facebook Pages connector only. Other platforms show "Not configured". |
| Composer and previews | Per-platform captions, platform previews, character counts | Partial. Per-platform character counts exist. No live platform previews. |
| Scheduling and calendar | Calendar views, drag to reschedule, timezone handling | Partial. Schedule by date and time. No calendar drag-and-drop. |
| Publishing | Automatic publish at set time, retries, status per destination | Partial. Worker with leases and retries. Per-destination status is not exposed in the API. |
| Media library | Upload, organize, search, reuse | Not implemented. Upload needs Cloudinary, which is not configured. Posts do not store media. |
| AI assistance | Captions, hashtags, rewrites | Partial. Uses OpenAI when a server key is set, otherwise labeled template output. |
| Approval workflow | Submit, review, approve, reject, comments | Partial. Backend implements it. The frontend exposes submit and approve only. |
| Analytics | Platform metrics, history, reports | Partial. Only Facebook Page follower counts. Engagement metrics stay unavailable. |
| Notifications | In-app alerts for publish results, expiry, approvals | Backend routes exist. No frontend UI. |
| Automation rules | Rules that trigger notifications or retries | Not implemented. |
| Team and roles | Members, roles, permissions | Partial. Roles exist in the backend. No member management UI. |
| Social inbox | Comments and DMs | Not in scope. Requires additional platform permissions. |

## 3. Platform API findings

### 3.1 Instagram (Instagram API with Instagram Login, or Facebook Login)

- Publishing requires a Business or Creator account. Personal accounts cannot be published to.
- Permissions depend on the login flow. Instagram Login uses `instagram_business_basic` and `instagram_business_content_publish`. Facebook Login uses `instagram_basic`, `instagram_content_publish`, and `pages_read_engagement`. Source: Meta developer docs, Content Publishing page, as summarized at [Meta Content Publishing](https://developers.facebook.com/documentation/instagram-platform/content-publishing).
- Publishing is a three-step flow: create a media container from a **publicly reachable** URL, wait for the container status to be FINISHED, then call `media_publish`. Source: same page, and a third-party summary at [Adeli](https://www.tryadeli.com/blog/post-to-instagram-via-api).
- Limit: 100 API-published posts per account in a rolling 24-hour window. A carousel counts as one post. Check usage with `GET /<IG_ID>/content_publishing_limit`. Source: Meta Content Publishing page. The third-party summary notes that Meta's example response shows a different quota_total, so the app must read the value from the response rather than hard-code it.
- Carousels: 2 to 10 items. Meta crops all items to the first item's aspect ratio.
- Media must be JPEG for images. Source: Meta Content Publishing page.
- Implication for PostWave: publishing needs a publicly reachable media URL. Signed URLs that expire quickly will fail. Media storage must be public (Cloudinary or equivalent). Rate limits must be enforced before queuing.

### 3.2 Facebook Pages

- Requires a Facebook Page and a Page access token. Permissions and app review were **not verified in this pass**. Check the Pages API reference before building beyond the existing connector.

### 3.3 TikTok Content Posting API

- Unaudited clients can post only to private accounts. Their posts use SELF_ONLY visibility. Source: TikTok developer docs, Direct Post reference and Content Sharing Guidelines, [developers.tiktok.com](https://developers.tiktok.com/docs/en/content-posting-api-reference-direct-post) and [content sharing guidelines](https://developers.tiktok.com/docs/en/content-sharing-guidelines).
- Unaudited clients: up to 5 users in a 24-hour window. Audit lifts the restriction. Source: content sharing guidelines.
- Per-creator posting cap is typically about 15 posts per day, shared across clients. Source: same.
- The app must query creator info before rendering the post page, show a privacy dropdown with no default, and honor the options returned. Source: Direct Post reference.
- Implication: until TikTok approves the audit, PostWave cannot publish public TikTok posts. The UI must say so.

### 3.4 X (Twitter) API

- X API v2 is pay-per-use as of February 2026. Source: [X pricing](https://docs.x.com/x-api/getting-started/pricing) (official, fetched via search summary) and [third-party summary](https://dev.to/xcropio/twitter-x-api-pricing-2026-pay-per-use-rates-enterprise-and-cost-per-tweet-2eam).
- Post create: $0.015 per request. Post create with a URL: $0.20 per request. Post reads: $0.005 per post. Source: official X pricing page summary above.
- Following, liking, and quote-posting through the API were removed from self-serve tiers. Source: third-party summary above. Verify before relying on this.
- Implication: cost per post with a link is high. The UI should show the cost or warn about links, and the app needs a billing setup on the X developer account.

### 3.5 LinkedIn, YouTube, Pinterest, Bluesky, Mastodon

**Not verified in this pass.** Required checks before building:
- LinkedIn: Community Management and Share on LinkedIn products, eligibility for Pages, app review.
- YouTube: Data API quota units per upload, OAuth scopes, audit for public uploads.
- Pinterest: Pinterest API access approval, Pin creation endpoint, board requirements.
- Bluesky: AT Protocol app passwords or OAuth, PDS endpoints, blob upload limits.
- Mastodon: per-instance OAuth app registration, media upload limits per instance.

These platforms should show "Not configured" until their credentials, approvals, and tests exist.

## 4. Features that need third-party approval

| Feature | Approval or credential needed |
|---|---|
| Instagram publishing | Meta app review for `instagram_content_publish` or `instagram_business_content_publish`, Business or Creator account |
| Facebook Pages publishing | Meta app review for Page publishing permissions |
| TikTok public posting | TikTok Content Posting API audit |
| X posting | Paid X developer credits, and billing set up |
| YouTube uploads | Google OAuth verification and YouTube Data API quota |
| Pinterest, LinkedIn | Platform developer product approval |
| Cloudinary media | Cloudinary account and credentials |
| AI generation | Provider API key (OpenAI or other) |

## 5. Recommended architecture

- **Single production backend: FastAPI** (`backend/app`). The Dockerfile and `render.yaml` already deploy it. The Express/Prisma code under `backend/src` and `backend/prisma` is not deployed by the current config and should be marked legacy, then removed in a separate, reviewed change.
- **Frontend:** React and Vite on Vercel, using `/api/*` rewrites to the Render backend.
- **Queue:** the current publishing queue is database-backed (jobs and leases in PostgreSQL). Jobs survive restarts. Redis or BullMQ is not needed unless throughput requires it. Document this choice rather than adding infrastructure.
- **Media:** Cloudinary (public URLs for platform fetch). No local disk.
- **Secrets:** server-side only. Access and refresh tokens encrypted at rest with versioned keys (the existing vault).
- **OAuth:** state validated server-side, PKCE where the platform supports it, and the connected account verified by a platform API call before it is stored.

## 6. Security recommendations

- Rate limiting on auth, OAuth, and publish endpoints. No rate limiting was found in the current backend.
- Webhook signature verification for any platform webhook (none implemented).
- SSRF protection for user-supplied media URLs.
- Strict upload validation (type, size, magic bytes).
- Audit log for connect, disconnect, approve, and publish.
- Follow OWASP API Security Top 10 and ASVS as the checklist.

## 7. Implementation priorities

1. Fix correctness gaps in what already exists: media on posts, per-destination status, notifications UI, approval UI, frontend tests.
2. Add rate limiting and security tests.
3. Add Cloudinary media library (requires credentials).
4. Add connectors one at a time, each behind real credentials and tests. Start with the platform whose approval is most likely to be granted.
5. Analytics snapshots from platform APIs only, with honest unavailable states.
6. Automation rules, after notifications and approvals are working.

## 8. Implemented vs planned

| Item | Status |
|---|---|
| Facebook Pages OAuth and publishing connector | Implemented. Testing with a real authorized account not done in this pass. |
| Instagram, LinkedIn, YouTube, TikTok, X, Bluesky, Mastodon, Pinterest connectors | Not implemented. Shown as "Not configured". |
| Database-backed publishing queue with leases and retries | Implemented (backend). |
| Approval workflow (backend) | Implemented (backend). Frontend partial. |
| Notifications (backend routes) | Implemented (backend). No frontend UI. |
| Media library | Not implemented. |
| Analytics | Partial (Facebook follower counts only). |
| AI generation | Partial (requires provider key for real output). |
| Automation center | Not implemented. |
| Calendar drag-and-drop | Not implemented. |
| API rate limiting | Not implemented. |
