"""Content rules that depend on the destination platform.

These are checked when content is saved and again when it is scheduled, so a version can never reach
the publisher in a shape its platform refuses. The checks here are conservative: the platform remains
the final authority, and any rejection it returns is stored as the job's error.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from app.core.errors import Unprocessable
from app.domain.enums import Platform

INSTAGRAM_CAPTION_MAX = 2200
MEDIA_URL_MAX = 2048

# Extensions the platform accepts. Instagram accepts JPEG images and MP4 or MOV videos.
_IMAGE_EXTENSIONS = (".jpg", ".jpeg")
_VIDEO_EXTENSIONS = (".mp4", ".mov")

# Platforms that can publish media through this application. Others accept text only for now.
MEDIA_PLATFORMS = frozenset({Platform.INSTAGRAM})


def media_type_for_url(url: str) -> str:
    """Validate a public HTTPS media URL and return "IMAGE" or "VIDEO"."""
    value = url.strip()
    if not value or len(value) > MEDIA_URL_MAX or any(ch.isspace() for ch in value):
        raise Unprocessable("Enter a single public media URL without spaces.", code="MEDIA_URL_INVALID")
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise Unprocessable("Media must be a public https:// URL.", code="MEDIA_URL_INVALID")
    path = parts.path.lower()
    if path.endswith(_IMAGE_EXTENSIONS):
        return "IMAGE"
    if path.endswith(_VIDEO_EXTENSIONS):
        return "VIDEO"
    raise Unprocessable("Media must be a JPEG image (.jpg) or an MP4 or MOV video.", code="MEDIA_TYPE_UNSUPPORTED")


def validate_for_platform(platform: str, body: str, media_type: str | None) -> None:
    """Raise Unprocessable if the content cannot be published to this platform as it stands."""
    if platform == Platform.INSTAGRAM:
        if media_type is None:
            raise Unprocessable(
                "Instagram posts need a public image or video URL. Add one before choosing Instagram.",
                code="MEDIA_REQUIRED",
            )
        if len(body) > INSTAGRAM_CAPTION_MAX:
            raise Unprocessable(
                f"Instagram captions can be at most {INSTAGRAM_CAPTION_MAX} characters.",
                code="CAPTION_TOO_LONG",
            )
        return
    if media_type is not None:
        raise Unprocessable(
            "Media can only be attached to Instagram posts for now. Remove the media or the other platforms.",
            code="MEDIA_NOT_SUPPORTED",
        )
