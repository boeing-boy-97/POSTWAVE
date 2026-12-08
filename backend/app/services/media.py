"""Media uploads to Cloudinary using a signed request. Without configuration, uploads fail explicitly."""

from __future__ import annotations

import hashlib
import time

import httpx

from app.core.config import get_settings
from app.core.errors import AppError, BadGateway

MAX_BYTES = 25 * 1024 * 1024
ALLOWED_PREFIXES = ("image/", "video/")


class StorageNotConfigured(AppError):
    status_code = 503
    code = "STORAGE_NOT_CONFIGURED"


def validate(content_type: str | None, size: int) -> None:
    if not content_type or not content_type.startswith(ALLOWED_PREFIXES):
        raise AppError("Only image and video files are supported.", code="UNSUPPORTED_MEDIA_TYPE")
    if size > MAX_BYTES:
        raise AppError("File is larger than 25 MB.", code="FILE_TOO_LARGE")


def sign(params: dict[str, str | int], api_secret: str) -> str:
    """Cloudinary signature: SHA-1 of the sorted params joined as key=value&..., plus the secret."""
    to_sign = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    return hashlib.sha1((to_sign + api_secret).encode("utf-8")).hexdigest()  # noqa: S324 - required by Cloudinary


async def upload(data: bytes, content_type: str, filename: str) -> dict[str, object]:
    """Upload to Cloudinary. The response is metadata only. The API secret never leaves the server."""
    settings = get_settings()
    if not (settings.cloudinary_cloud_name and settings.cloudinary_api_key and settings.cloudinary_api_secret):
        raise StorageNotConfigured(
            "Media storage is not configured. Add Cloudinary credentials to enable uploads.",
        )
    timestamp = int(time.time())
    signature = sign({"timestamp": timestamp}, settings.cloudinary_api_secret)
    url = f"https://api.cloudinary.com/v1_1/{settings.cloudinary_cloud_name}/auto/upload"
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            res = await client.post(
                url,
                data={"api_key": settings.cloudinary_api_key, "timestamp": timestamp, "signature": signature},
                files={"file": (filename, data, content_type)},
            )
            res.raise_for_status()
            body = res.json()
    except httpx.HTTPError as exc:
        raise BadGateway("Upload failed. Please try again.", code="UPLOAD_FAILED") from exc
    return {
        "url": body["secure_url"],
        "publicId": body["public_id"],
        "size": body.get("bytes", len(data)),
        "format": body.get("format", ""),
        "resourceType": body.get("resource_type", "video" if content_type.startswith("video/") else "image"),
        "width": body.get("width"),
        "height": body.get("height"),
        "duration": body.get("duration"),
    }


STOCK_PRESETS = [
    {
        "id": "stock_1",
        "url": "https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=800&auto=format&fit=crop&q=80",
        "title": "Gradient Aesthetic",
    },
    {
        "id": "stock_2",
        "url": "https://images.unsplash.com/photo-1507238691740-187a5b1d37b8?w=800&auto=format&fit=crop&q=80",
        "title": "Minimalist Workspace",
    },
    {
        "id": "stock_3",
        "url": "https://images.unsplash.com/photo-1551288049-bebda4e38f71?w=800&auto=format&fit=crop&q=80",
        "title": "Data Analytics Screen",
    },
    {
        "id": "stock_4",
        "url": "https://images.unsplash.com/photo-1460925895917-afdab827c52f?w=800&auto=format&fit=crop&q=80",
        "title": "Digital Growth Chart",
    },
    {
        "id": "stock_5",
        "url": "https://images.unsplash.com/photo-1581291518857-4e27b48ff24e?w=800&auto=format&fit=crop&q=80",
        "title": "UI UX Design Flow",
    },
]
