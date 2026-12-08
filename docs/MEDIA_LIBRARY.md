# Media Library

Stage 4 of the staged plan. Uploads are stored in Cloudinary and recorded per user and per workspace.

## Rules
- Only the uploader can list, use, or delete a library file. Workspace roles do not override this.
- A post may use media only if it is one of the caller's active library files in that workspace, or one
  of the public stock presets (`GET /api/upload/presets`). Any other URL is refused with
  `MEDIA_NOT_IN_LIBRARY`. This applies to creating and editing posts.
- A bare external URL in `POST /api/upload` is refused with `EXTERNAL_MEDIA_NOT_SUPPORTED`.
- Viewers cannot upload. Editors, admins, and owners can.
- Deleting is a soft delete. A file used by a scheduled, approved, pending, or publishing post cannot be
  deleted (`MEDIA_IN_USE`), because the publishing worker would fail on it.
- Other members get `NOT_FOUND` for files they do not own, so ids cannot be probed.

## Endpoints
| Method | Path | Notes |
|---|---|---|
| POST | `/api/upload` | Multipart `file` plus form `workspace_id`. Returns `url`, `publicId`, `assetId`, `thumbnailUrl`. Rate limited. |
| GET | `/api/workspaces/{ws}/media` | Caller's active files, newest first. Each has `thumbnailUrl`, dimensions, duration. |
| DELETE | `/api/workspaces/{ws}/media/{asset_id}` | Owner-only soft delete. Returns `{"deleted": true}`. |

Upload checks, in order: a workspace is given, the caller can write there, MIME type is image or video,
size is at most 25 MB. Storage runs only after these pass. If Cloudinary is not configured the response is
`503 STORAGE_NOT_CONFIGURED`, and nothing is recorded.

## Thumbnails and previews
Built from the public id with Cloudinary transformations, so no extra API call is made:
- Images: a 320 px cropped, auto-quality image.
- Videos: the first frame as JPEG.
- If `CLOUDINARY_CLOUD_NAME` is empty, `thumbnailUrl` is null.

## Storage and database
- Table `media_assets` (migration `c9d0e1f2a3b4`). Unique on `(workspace_id, public_id)`.
- Row-level security: visible and writable only to the uploader while still a workspace member.
- Downgrade drops the table. Uploaded files stay in Cloudinary.

## Limits (not done in this stage)
- **No library picker in the composer yet.** The composer still uploads one file at a time and attaches it.
  The list and delete endpoints exist, and `api.getMediaLibrary()` and `api.deleteMedia()` are in the client,
  but no screen calls them yet.
- **Cloudinary objects are not purged** when a file is deleted. The row is hidden. The file remains in Cloudinary.
- **Orphaned upload:** if Cloudinary accepts a file but the database write fails, the file stays in Cloudinary
  with no row. This is rare, and it is recorded here so it can be cleaned up.
- **Video processing** (transcoding, duration limits) is not checked by this code. The duration and dimensions
  are taken from Cloudinary's response when present.
- **Not verified live.** Mock tests only (`backend/tests/test_media_library.py`). Cloudinary has not been
  called from this sandbox.
- Stock preset URLs remain allowed for posts, as before.
