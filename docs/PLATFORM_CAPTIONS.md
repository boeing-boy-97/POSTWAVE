# Per-platform captions (Stage 5)

## What it does
- The composer keeps one master text and an optional caption per platform tab.
- A caption is sent only for a selected destination and only when it is not blank.
- Each destination is validated with its own text. A too-long caption is refused with `CAPTION_TOO_LONG`, and the message starts with the platform name (for example `X: ...`). Details carry `platform` and `account_id`.
- A caption for a platform that is not selected is refused with `PLATFORM_BODY_NOT_SELECTED`. Unknown platform keys are refused with `PLATFORM_BODY_INVALID`.
- The publishing worker sends each account the caption written for its platform. Otherwise it sends the master text.
- Captions are stored on the post version as `platform_bodies` (nullable JSON text). Migration `d0e1f2a3b4c5`, which adds one nullable column and is not destructive.
- Posts without captions keep their previous content hash.

## Limits
Limits in `backend/app/domain/platform_rules.py` (`CAPTION_LIMITS`) are working values. **They must be checked against each provider's current documentation before a connector ships.** Only Instagram, Facebook, X, Bluesky, Threads, LinkedIn, TikTok, and Pinterest have a limit here. YouTube and Mastodon have none yet.

## Tests
- `backend/tests/test_platform_captions.py`: 11 tests (mock). Covers rules, per-destination validation, storage and hash, and worker delivery using `FakeConnector`. No provider is contacted.
- `frontend/src/lib/platformCaptions.test.ts`: payload building and the `TWITTER` to `X` key mapping.

## Not yet done
- The preview shows the caption for the active tab. It does not yet show what each account will receive after validation.
- Captions are not yet shown when reopening a saved post for editing.
