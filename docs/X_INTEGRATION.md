# X (Twitter) connector (Stage 6)

Status: **implemented in code, mock-tested only.** No live X account has been connected and no live post has
been made. Billing has not been tested. Live verification is pending a funded developer app.

## Setup (owner, once)
1. Create an app in the X Developer Console (console.x.com). Enable **OAuth 2.0** with a confidential client.
2. Add **credits** to the account. The API is **pay-per-use**: each create request is billed from the balance,
   and requests are refused when the balance runs out. Enroll the app in a project as the console requires.
3. Add the callback URL `<PUBLIC_API_URL>/api/oauth/x/callback` (or `X_REDIRECT_URI`, which must match exactly).
4. Set `X_CLIENT_ID` and `X_CLIENT_SECRET` on the backend (both or neither).
5. Customers never enter these values. They press **Connect X** and approve X's authorization page.

## What it does
- OAuth 2.0 Authorization Code with **PKCE (S256)**. Scopes: `tweet.read tweet.write users.read offline.access`.
- Refuses the connection if the token response lists scopes and `tweet.write` is missing, or if no refresh token is
  returned.
- Publishes text posts (up to 280 characters) with `POST https://api.x.com/2/tweets`. The post id comes from `data.id`.
- Refreshes the access token a few minutes before it expires. The refresh token is single-use, so the new one
  replaces the stored one in the same write.
- Status is read from `GET /2/tweets/{id}`.

## Billing and limits (third-party summaries, verify in the console)
- Per create request: about $0.015. A post containing a URL: about $0.20. These figures come from third-party
  summaries of X's pricing page, not from the official page, which could not be fetched. Confirm before launch.
- Per-user limit on posting: about 100 per 15 minutes. Per-app limit: about 10,000 per 24 hours, shared by every
  connected account.
- Failed requests are not billed, per those summaries. A timed-out create is **not retried** by PostWave, because a
  retry can publish and pay for a duplicate.

## What it does not do
- Revoke the app grant. Disconnect is local. The customer removes the app in X settings.
- Media, replies, quote posts, polls, and duplicate detection (X has no idempotency key).

## Known risks
- A refresh request that times out after X has rotated the refresh token leaves the stored token unusable. That account
  then has to reconnect. This has not been observed live.
- A brand-new app may fail the first publish with "client-not-enrolled" until it is enrolled in a funded project.

## Tests
`backend/tests/test_x.py`: 22 mock tests using `httpx.MockTransport`. They are labelled as mock. One of them runs a
scheduled X post through the real publishing worker with mocked HTTP.
