# LinkedIn connector (Stage 6)

Status: **implemented in code, mock-tested only.** No live LinkedIn member has been connected and no live
post has been made. Live verification is pending credentials and an enabled app.

## Setup (owner, once)
1. In the LinkedIn Developer Portal, create an app. On its **Products** tab, request
   **Share on LinkedIn** (provides `w_member_social`) and **Sign In with OpenID Connect** (provides `openid`
   and `profile`). Check the Products tab for any access restriction before asking members to connect.
2. On the **Auth** tab, copy the **Client ID** and **Client Secret**. Add the redirect URL
   `<PUBLIC_API_URL>/api/oauth/linkedin/callback` (or `LINKEDIN_REDIRECT_URI`, which must match exactly).
3. Set `LINKEDIN_CLIENT_ID` and `LINKEDIN_CLIENT_SECRET` on the backend (both or neither).
4. Customers never enter these values. They press **Connect LinkedIn** and approve LinkedIn's consent screen.

## What it does
- Connect through LinkedIn's official 3-legged OAuth. Requests `openid profile w_member_social`.
- Refuses the connection if the token response lists scopes and `w_member_social` is missing.
- Identity from the OpenID userinfo endpoint (`sub`). The account is `urn:li:person:{sub}`.
- Publish text posts (up to 3000 characters) to the member's own feed through the Posts API
  (`POST /rest/posts`). The new post URN comes from the `x-restli-id` response header.
- A success without that header, a timeout after the post call, or a server error after sending, is
  ambiguous and goes to review. It is never retried blindly.

## What it does not do
- **Refresh.** Access tokens last 60 days. LinkedIn issues refresh tokens only to approved partners, so members
  reconnect when a token expires. The worker reports this as a reconnect request.
- **Revoke.** Disconnect is local. The member removes the app in LinkedIn settings.
- **Images, video, documents, carousels, polls, company pages.** Not implemented. Media posts are refused.
- **Duplicate detection.** No client-supplied idempotency key is used, so lookup is unsupported.

## Version header
Every request sends `Linkedin-Version: 202601`. LinkedIn sunsets that version on **2027-01-15**. Update
`LINKEDIN_VERSION` in `backend/app/integrations/linkedin/connector.py` to a supported version before then.

## Sources
Official LinkedIn documentation (learn.microsoft.com/linkedin): Posts API, Authorization Code Flow,
Sign In with LinkedIn using OpenID Connect.

## Tests
`backend/tests/test_linkedin.py`: 18 mock tests using `httpx.MockTransport`, labelled as mock. One of them runs a
scheduled LinkedIn post through the real publishing worker with mocked HTTP.
