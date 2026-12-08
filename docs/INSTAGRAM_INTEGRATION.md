# Instagram integration

Status: **implemented and mock-tested. Live OAuth and live publishing are not verified.** No live Meta app or Instagram test account was available when this was built. Everything in the test suite that touches Meta uses a mock transport and is labeled as mock. Treat live behavior as unverified until the checklist in section 9 is complete and a real test account has connected and published.

## 1. Which Meta API, and why

PostWave uses the **Instagram API with Instagram Login** (Meta calls the login "Business Login for Instagram"). It is the only Instagram path used. It is not the Facebook Login path.

| | Instagram API with Instagram Login (used) | Instagram API with Facebook Login (not used) |
|---|---|---|
| Login | `https://www.instagram.com/oauth/authorize` | Facebook Login dialog |
| Token | Instagram User access token | Facebook Page access token |
| Host | `graph.instagram.com` (token exchange at `api.instagram.com`) | `graph.facebook.com` |
| Permissions | `instagram_business_basic`, `instagram_business_content_publish` | `instagram_basic`, `instagram_content_publish`, `pages_read_engagement` (plus Page roles) |
| Account needed | Instagram Business or Creator account | Instagram account linked to a Facebook Page |

Reasons for the choice:

- It does not require a Facebook Page to be linked, which matches what the customer asked for.
- The Facebook Pages connector stays separate. Its tokens and scopes are never sent to Instagram, and Instagram tokens are never sent to `graph.facebook.com`. The two connectors share only the generic Meta error parser.
- The Meta documentation (Content Publishing page, updated October 20, 2026) describes this login type with the two permissions above.

Mixing the two would mean one token that works for neither, so each platform keeps its own connector, scopes, and tokens.

## 2. Endpoints used

| Step | Method and URL | Notes |
|---|---|---|
| Authorize | `GET https://www.instagram.com/oauth/authorize` | `client_id`, `redirect_uri`, `response_type=code`, `scope=instagram_business_basic,instagram_business_content_publish`, `state`. |
| Exchange code | `POST https://api.instagram.com/oauth/access_token` | Form body: `client_id`, `client_secret`, `grant_type=authorization_code`, `redirect_uri`, `code`. Returns `user_id` and `permissions`. The `#_` suffix that Meta appends to the code is removed. |
| Long-lived token | `GET https://graph.instagram.com/access_token` | `grant_type=ig_exchange_token`. Valid for 60 days. |
| Refresh | `GET https://graph.instagram.com/refresh_access_token` | `grant_type=ig_refresh_token`. The token must be at least 24 hours old and not expired. Used when the token is within 7 days of expiry. |
| Account | `GET https://graph.instagram.com/{version}/me` | Returns the real `user_id`, `username`, `name`, and `account_type`. |
| Create container | `POST /{IG_ID}/media` | `image_url` plus `caption` for images. `media_type=REELS` plus `video_url` plus `caption` for video. |
| Container status | `GET /{IG_CONTAINER_ID}?fields=status_code` | Polled until `FINISHED`. |
| Publish | `POST /{IG_ID}/media_publish` | `creation_id` = the container id. Returns the published media id. |

The Graph version is set by `INSTAGRAM_GRAPH_VERSION` (default `v27.0`). Check the current version in Meta's changelog before go-live.

## 3. Permissions and what the code checks

- Both scopes are **required**. If Meta does not report `instagram_business_content_publish` as granted, the connection is refused and nothing is stored.
- Only **Business** and **Creator** accounts are accepted. A `PERSONAL` account, or a response without an account type, is refused. PostWave does not guess the type.
- The account identity must include the Instagram user id. Otherwise the connection is refused as an invalid identity.
- Follower counts and other metrics are **not** requested or shown. They are shown only if a real endpoint returns them. None does at present.

## 4. Media and caption rules

Source: Meta's Content Publishing reference, plus PostWave's own conservative checks in `backend/app/domain/platform_rules.py`.

- Media must be a **public `https://` URL**, with no credentials, no spaces, and at most 2,048 characters. Meta fetches the file, so it must be reachable at publish time.
- **Images: JPEG only.** PostWave accepts a path ending in `.jpg` or `.jpeg`. The check is by URL extension, which is stricter than the file contents. A URL that serves a non-JPEG file will be refused by Meta, and that refusal is stored as the publish error.
- **Video: MP4 or MOV**, published as `REELS`. The reference lists `video_url` with `REELS` as a supported single-video container.
- Carousels are **not implemented**. Stories are not implemented.
- Captions: PostWave allows up to 2,200 characters. Meta's reference is the authority; if Meta's limit changes, change `INSTAGRAM_CAPTION_MAX`.
- Instagram posts require media. Attaching media to any other platform is refused, because the other connectors cannot publish it.
- The preset gallery images in the composer are not `.jpg` URLs, so they are refused for Instagram. Upload a JPEG instead.

## 5. Publish flow

1. **Revalidate.** Before any provider call, the worker confirms the post is still approved and the account is connected, that the owner is still an approver in the workspace, and that the token is usable. See `docs/MULTI_TENANT_ACCOUNTS.md` section 3.
2. **Token.** If the token is inside the 7-day refresh window it is refreshed first. An expired token is never sent. A dead or revoked token marks the account for reconnect (`TOKEN_EXPIRED`) and fails the job without a retry.
3. **Container.** A container is created once. Its id is stored on the job (`provider_container_id`). Any retry reuses that id and never creates a second container.
4. **Processing.** `status_code` is polled every 30 seconds. `IN_PROGRESS` is not a failure and does not consume the retry budget. The poll stops after about 30 minutes (`PROCESSING_TIMEOUT`).
   - `FINISHED`: continue.
   - `ERROR`, `EXPIRED`: the job fails permanently. Nothing is published.
   - `PUBLISHED`: the media was already published, so the result is unknown and the job goes to review.
5. **Publish.** `media_publish` is called once for the container.
   - A success response with a media id: the post is marked **published**, with that provider id stored.
   - A clear rejection (4xx with an error from Meta): the job fails permanently, and the error text from Meta is stored and shown.
   - A timeout, a 5xx, or a success response without an id: **ambiguous**. The job goes to review and is **not** published again automatically, because the earlier request may have succeeded.
6. **Status.** A post is shown as published only after step 5 returns a media id. Until then it shows as publishing or failed.

Rate limit: Meta allows 100 API-published posts per Instagram account in any 24-hour period. The limit is enforced by Meta on `media_publish`. PostWave surfaces Meta's refusal as the publish error. It does not yet check `content_publishing_limit` before publishing, so that is a follow-up.

## 6. Errors shown to users

Raw provider error text is stored on the publish attempt for support. The message shown in the app is plain language. Codes, HTTP statuses, and provider product names are not shown in the UI.

| Situation | Stored outcome | User sees |
|---|---|---|
| Permission denied on the Meta screen | Nothing stored | "The connection was cancelled on the platform." |
| Invalid, reused, or expired state | Rejected before any Meta call | "This connection link has expired or was already used." |
| Code exchange failed | Rejected | "The platform did not complete the connection." |
| Publish permission missing | Rejected | Connection refused. |
| Personal account | Rejected | Connection refused. Business or Creator account needed. |
| Revoked or expired token | Account needs reconnect | "Permission expired. Reconnect this account." |
| Media refused by Meta | Permanent failure, Meta's message stored | The stored message. |
| Container processing too long | Permanent failure | "The platform did not finish processing the media in time. Publish again to retry." |
| Unknown outcome | Review | Needs review. Not published again automatically. |

## 7. Configuration

Set on Render for both the web service and the worker, and in `.env` for local work. Values are secret and must never be committed or sent to the browser.

| Variable | Required | Notes |
|---|---|---|
| `INSTAGRAM_APP_ID` | Yes, with the secret | The Instagram app ID from the Instagram product settings. |
| `INSTAGRAM_APP_SECRET` | Yes, with the id | Server-side only. Never in the frontend. |
| `INSTAGRAM_GRAPH_VERSION` | No | Default `v27.0`. |
| `INSTAGRAM_REDIRECT_URI` | No | If set, must exactly match a redirect URI registered in Meta. If empty, `<PUBLIC_API_URL>/api/oauth/instagram/callback` is used. |

Both `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET` must be set, or neither. If only one is set, the server refuses to start. With neither set, Instagram is reported as not set up, the Accounts page says so, and the connect button is unavailable.

These are separate from `META_APP_ID` and `META_APP_SECRET`, which belong to the Facebook Pages connector. You can configure either or both.

## 8. Meta setup (manual steps)

Menu names change in Meta's dashboard. Confirm each step against the current dashboard.

1. Create or choose a Meta app at developers.facebook.com. Choose the business type.
2. Add the **Instagram** product and set up **Instagram API with Instagram Login**.
3. In the Instagram product settings, copy the **Instagram app ID** and **Instagram app secret** into Render as `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET`.
4. Add the redirect URI to the Business Login settings: `https://postewave.vercel.app/api/oauth/instagram/callback`. Use the value of `PUBLIC_API_URL` on Render if it differs. It must match exactly, including the scheme and trailing path.
5. Request the permissions `instagram_business_basic` and `instagram_business_content_publish`.
6. **Privacy policy URL and data deletion instructions.** Meta requires both for an app that is live. PostWave does not have these pages yet. They must be written and published before App Review. Do not use placeholder URLs.
7. **Business verification** may be required by Meta for advanced access. Check the Meta dashboard.
8. **Test users.** Add the Instagram accounts you will test with as testers under the app roles. Test accounts must be Business or Creator accounts.
9. **App Review.** Advanced access is required for the two permissions for users outside the app's roles. Meta needs a screencast of the connect flow and of the publish flow, and written use-case notes.

## 9. Approval checklist

- [ ] Meta app created. Instagram API with Instagram Login set up.
- [ ] `INSTAGRAM_APP_ID` and `INSTAGRAM_APP_SECRET` set on the web service and the worker on Render, with no values in git.
- [ ] Redirect URI registered and identical to the deployed callback.
- [ ] Privacy policy page live at a public URL.
- [ ] Data deletion instructions live at a public URL, and the deletion path tested.
- [ ] Business verification complete, if Meta requires it.
- [ ] Test Business account and test Creator account added as testers and connected through the live flow.
- [ ] Live image publish: approved post, scheduled, published, and the stored provider id matches the post on Instagram.
- [ ] Live video publish, if video is offered to customers.
- [ ] Revoked-access test: revoke the app in Instagram settings, confirm the account shows "Reconnect" and nothing is published.
- [ ] App Review submitted with screencasts. Approved for advanced access.
- [ ] Results recorded in `docs/POSTWAVE_IMPLEMENTATION_REPORT.md`, replacing the "not verified" entries.

## 10. Test coverage (mock)

`backend/tests/test_instagram.py` (mock transport, labeled as mock):

- OAuth: authorization URL scopes, token exchange, granted-permission check, missing permission, invalid code, provider outage, secret kept server-side, account identity (business, creator, personal, missing type, missing id), token refresh, dead token.
- Publishing: image, video (`REELS`), reuse of an existing container, processing poll, error status, already-published status, timeout after publish, server error on publish (not retried), missing ids, rejected media, no-media refusal.
- Worker, with the real connector and mocked Meta: publish only after confirmation, polling without recreating the container, expired container, ambiguous publish goes to review and is not repeated, revoked access, refresh inside the window, no refresh outside it, owner removed, no token in logs, encrypted at rest.
- Configuration: registration with Instagram credentials only, no registration without them, both-or-neither validation.
- Content rules: supported and unsupported media URLs, missing media, caption over the limit, media on a non-Instagram platform.

`backend/tests/test_account_ownership.py` and `backend/tests/test_rls_accounts.py` cover ownership and the callback claim rules.

`frontend/src/lib/accountMessages.test.ts` covers the connection-result copy and the pre-save eligibility rules. These are unit tests, with no network calls.

## 11. Not verified

- Live OAuth against Instagram. No test account was connected.
- Live publishing of images or video, and the Meta status values on a real container.
- Behavior of the Meta rate-limit response.
- Whether a real Business account returns a `user_id` and `account_type` with the field names used here. The mock follows the documented shape.
