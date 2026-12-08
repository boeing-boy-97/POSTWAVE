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
PLATFORM_BODY_MAX = 10_000
MAX_PLATFORM_BODIES = 10

# Caption limits in characters, for platforms with a connector planned. Each value comes from the
# provider's published limit and must be checked against current provider docs before a connector ships.
CAPTION_LIMITS: dict[str, int] = {
    Platform.INSTAGRAM: INSTAGRAM_CAPTION_MAX,
    Platform.X: 280,
    Platform.BLUESKY: 300,
    Platform.THREADS: 500,
    Platform.FACEBOOK: 63_206,
    Platform.LINKEDIN: 3_000,
    Platform.TIKTOK: 2_200,
    Platform.PINTEREST: 500,
}

PLATFORM_LABELS: dict[str, str] = {
    Platform.INSTAGRAM: "Instagram",
    Platform.FACEBOOK: "Facebook Pages",
    Platform.LINKEDIN: "LinkedIn",
    Platform.YOUTUBE: "YouTube",
    Platform.TIKTOK: "TikTok",
    Platform.X: "X",
    Platform.BLUESKY: "Bluesky",
    Platform.MASTODON: "Mastodon",
    Platform.PINTEREST: "Pinterest",
    Platform.THREADS: "Threads",
}


def clean_platform_bodies(raw: dict[str, str] | None) -> dict[str, str] | None:
    """Normalise per-platform captions. Blank entries are dropped. Unknown platforms are refused."""
    if not raw:
        return None
    if len(raw) > MAX_PLATFORM_BODIES:
        raise Unprocessable("Too many platform captions.", code="PLATFORM_BODY_INVALID")
    out: dict[str, str] = {}
    for platform, text in raw.items():
        if platform not in Platform.ALL:
            raise Unprocessable(f"Unknown platform for a caption: {platform}.", code="PLATFORM_BODY_INVALID")
        value = (text or "").strip()
        if not value:
            continue
        if len(value) > PLATFORM_BODY_MAX:
            raise Unprocessable("A platform caption is too long.", code="PLATFORM_BODY_INVALID")
        out[platform] = value
    return out or None


def body_for_platform(master: str, platform_bodies: dict[str, str] | None, platform: str) -> str:
    """The text a destination receives: its own caption when one was written, otherwise the master text."""
    if platform_bodies and platform in platform_bodies:
        return platform_bodies[platform]
    return master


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
    limit = CAPTION_LIMITS.get(platform)
    if limit is not None and len(body) > limit:
        raise Unprocessable(
            f"{PLATFORM_LABELS.get(platform, platform)} captions can be at most {limit} characters.",
            code="CAPTION_TOO_LONG",
        )
    if platform == Platform.INSTAGRAM:
        if media_type is None:
            raise Unprocessable(
                "Instagram posts need a public image or video URL. Add one before choosing Instagram.",
                code="MEDIA_REQUIRED",
            )
        return
    if media_type is not None:
        raise Unprocessable(
            "Media can only be attached to Instagram posts for now. Remove the media or the other platforms.",
            code="MEDIA_NOT_SUPPORTED",
        )


def captions_of(version_platform_bodies: str | None) -> dict[str, str] | None:
    """Parse the stored JSON of a version's per-platform captions. Returns None when there are none."""
    import json

    if not version_platform_bodies:
        return None
    data = json.loads(version_platform_bodies)
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else None
