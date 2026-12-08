"""Owner-only provider status. Visible only to emails listed in PLATFORM_OWNER_EMAILS.

Every other caller, including signed-in customers, gets 403 with no detail about the platform list.
The response contains configuration status and public callback URLs. It never contains secret values.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter

from app.api.deps import CurrentUser
from app.core.config import get_settings
from app.core.errors import Forbidden
from app.integrations.registry import registered_platforms
from app.integrations.status import is_platform_owner, provider_statuses
from app.models import User
from app.services.accounts import redirect_uri_for

router = APIRouter(prefix="/api/platform-owner", tags=["owner"])


@router.get("/providers")
def providers(user: User = CurrentUser) -> dict[str, Any]:
    settings = get_settings()
    if not is_platform_owner(settings, user.email):
        raise Forbidden("You do not have access to this page.")
    return {
        "providers": provider_statuses(settings, set(registered_platforms()), redirect_uri_for),
        "generated_at": datetime.now(UTC).isoformat(),
    }
