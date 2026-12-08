# Threads connector (Stage 6)

Status: **implemented in code, mock-tested only.** No live Threads account has been connected and no
live publish has been made. Live verification is pending credentials and provider approval.

## Setup (owner, once)
1. In the Meta app, add the **Threads use case**. Copy the **Threads App ID** and **Threads App secret**.
2. Set `THREADS_APP_ID` and `THREADS_APP_SECRET` on the backend (both or neither).
3. Add the redirect URI `<PUBLIC_API_URL>/api/oauth/threads/callback` to the Threads app's valid OAuth
   redirect URIs. Optionally set `THREADS_REDIRECT_URI` to override it, and it must match exactly.
4. Customers never enter these values. They press **Connect Threads** and approve the Threads
   authorization window.

## Permissions
- `threads_basic`: required for every call.
- `threads_content_publish`: required to publish. Accounts that are not app testers need **App Review**
  approval for this permission and a published app. Until then, only added Threads testers can connect.

## What it does
- Connect through the official authorization window. Short-lived token exchanged for a 60-day token.
- Refresh the long-lived token before expiry (from 24 hours old, a week before expiry).
- Publish TEXT (up to 500 characters), single IMAGE, or single VIDEO from a public https URL.
- Two steps: create a container, wait for `FINISHED`, then `threads_publish`. A retry reuses the container.
- A publish call that times out is ambiguous and goes to review. It is not retried.

## What it does not do
- Revoke the app grant. Disconnect is local. The customer removes the app in Threads settings.
- Carousels, replies, insights, posts listing, or duplicate detection (Threads has no idempotency key).

## Sources
Official Threads API documentation (developers.facebook.com/docs/threads): posts, publishing reference,
get started, access tokens, and long-lived tokens. Endpoints use `https://graph.threads.com/v1.0`.
Authorization uses `https://threads.com/oauth/authorize`.

## Tests
`backend/tests/test_threads.py`: 18 mock tests using `httpx.MockTransport`. They are labelled as mock.
One of them runs a scheduled Threads post through the real publishing worker with mocked HTTP.
