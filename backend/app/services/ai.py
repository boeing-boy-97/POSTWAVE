"""Text generation. Uses OpenAI when a server-side key is configured; otherwise returns clearly
labelled template output. Template output never carries invented metrics or claims."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app.core.config import get_settings

logger = logging.getLogger("socialpilot.ai")
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
DEFAULT_TONE = "Professional & Engaging"

PLATFORM_KEYS = ("INSTAGRAM", "LINKEDIN", "X", "TWITTER", "YOUTUBE", "FACEBOOK", "TIKTOK", "THREADS", "TELEGRAM")


def _template_post(topic: str, platform: str, tone: str) -> dict[str, Any]:
    t = topic.strip()
    if platform == "LINKEDIN":
        primary = (
            f"Why teams are rethinking {t}.\n\n"
            "A consistent process beats occasional bursts of effort. Here is the approach we use:\n"
            "1. Define the outcome you want.\n2. Plan the content that supports it.\n"
            "3. Review before anything goes out.\n\nWhat has worked for your team?"
        )
        tags = ["#Leadership", "#Operations", "#SocialMediaStrategy"]
    elif platform in ("X", "TWITTER"):
        primary = (
            f"1/3 Rethinking {t}. Three rules that hold up.\n2/3 Plan the outcome first.\n"
            "3/3 Review before you publish."
        )
        tags = ["#BuildInPublic", "#Productivity"]
    else:
        primary = (
            f"{t}: three principles worth applying this week.\n\n"
            "1. Be consistent.\n2. Make it easy to act on.\n3. Start a conversation.\n\n"
            "What would you add?"
        )
        tags = ["#ContentStrategy", "#SocialMediaMarketing", "#CreatorEconomy"]
    variations = [
        f"A quick take on {t}: most of the work is planning, not writing.",
        f"Save this for your next content sprint: a simple way to approach {t}.",
    ]
    return {
        "primaryContent": primary,
        "variations": variations,
        "suggestedHashtags": tags,
        "source": "template",
        "model": None,
        "tone": tone,
    }


async def generate_post(
    *,
    topic: str,
    platform: str,
    tone: str,
    audience: str | None,
    instructions: str | None,
    brand_context: list[str],
) -> dict[str, Any]:
    settings = get_settings()
    fallback_reason: str | None = None
    if settings.openai_api_key:
        system = (
            "You write social media posts. Respond strictly as JSON with keys "
            '"primaryContent" (string), "variations" (array of 2 strings), "suggestedHashtags" (array of 5-8 strings). '
            "Do not invent statistics, testimonials or claims.\n"
            f"Platform: {platform}\nTone: {tone}\nAudience: {audience or 'general'}\n"
            + ("Brand context:\n" + "\n".join(brand_context) if brand_context else "")
        )
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                res = await client.post(
                    OPENAI_URL,
                    headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                    json={
                        "model": settings.ai_model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": f"Topic: {topic}\nInstructions: {instructions or 'none'}"},
                        ],
                        "response_format": {"type": "json_object"},
                        "temperature": 0.7,
                        "max_tokens": settings.ai_max_tokens,
                    },
                )
                res.raise_for_status()
                parsed = json.loads(res.json()["choices"][0]["message"]["content"])
            return {
                "primaryContent": str(parsed.get("primaryContent", "")),
                "variations": [str(v) for v in parsed.get("variations", [])][:4],
                "suggestedHashtags": [str(h) for h in parsed.get("suggestedHashtags", [])][:12],
                "source": "ai",
                "model": settings.ai_model,
                "tone": tone,
            }
        except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
            logger.warning("AI provider failed, using labelled template output: %s", type(exc).__name__)
            fallback_reason = "PROVIDER_ERROR"
    else:
        fallback_reason = "NOT_CONFIGURED"

    result = _template_post(topic, platform, tone)
    result["fallbackReason"] = fallback_reason
    return result


def adapt_all_platforms(master: str) -> dict[str, Any]:
    """Rules-based adaptation. Labelled as template output; no quality or engagement scores."""
    text = master.strip()
    variants = {
        "INSTAGRAM": f"{text}\n\nSave this for later.\n\n#ContentCreator #SocialMedia",
        "LINKEDIN": f"{text}\n\nWhat is your take? Share it in the comments.\n\n#Leadership #Operations",
        "X": text[:270] + ("..." if len(text) > 270 else ""),
        "TWITTER": text[:270] + ("..." if len(text) > 270 else ""),
        "YOUTUBE": f"Community update: {text}\n\nTell us what you want covered next.",
        "FACEBOOK": f"{text}\n\nLet us know what you think below.",
        "THREADS": f"{text}\n\nAgree?",
        "TIKTOK": f"[Hook] {text[:120]}\n[Point] Explain the key idea in one sentence.\n[CTA] Follow for more.",
        "TELEGRAM": f"{text}\n\nRead more on our channel.",
    }
    return {
        "masterContent": text,
        "variants": variants,
        "suggestedHashtags": ["#SocialMediaStrategy", "#ContentMarketing"],
        "source": "template",
    }
