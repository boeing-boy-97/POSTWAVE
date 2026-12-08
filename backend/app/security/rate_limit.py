"""Fixed-window rate limiting for the API.

Limits are per client IP and per rule. The first matching rule applies. Requests that match no
rule (static files, the SPA) are not limited.

Storage is process-local. That is correct for one web instance. If the web service is scaled to
several instances, each instance enforces its own limit, so the effective limit grows with the
instance count. Move the store to a shared backend (for example Redis) before scaling out.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

Matcher = Callable[[str, str], bool]  # (method, path) -> bool


@dataclass(frozen=True)
class Rule:
    name: str
    limit: int
    window_seconds: int
    matches: Matcher


def _prefix(prefix: str, methods: frozenset[str] | None = None) -> Matcher:
    def match(method: str, path: str) -> bool:
        return path.startswith(prefix) and (methods is None or method in methods)

    return match


def _path_suffix(suffix: str, method: str) -> Matcher:
    def match(m: str, path: str) -> bool:
        return m == method and path.endswith(suffix)

    return match


MUTATING = frozenset({"POST", "PUT", "DELETE", "PATCH"})

DEFAULT_RULES: tuple[Rule, ...] = (
    # Health checks come from the platform on a fixed schedule. They are never limited.
    Rule("health", 10**9, 60, lambda m, p: p == "/api/health"),
    # Sign-in, sign-up, password reset. Only state-changing calls: /auth/me is called on every page load.
    Rule("auth", 20, 60, _prefix("/api/auth/", MUTATING)),
    # OAuth start and callbacks (Facebook, Google).
    Rule("oauth", 30, 60, _prefix("/api/oauth/")),
    Rule("google-oauth", 30, 60, _prefix("/api/auth/google/")),
    # Publishing actions reach external platforms and must not be spammed.
    Rule("publish", 30, 60, _path_suffix("/publish-now", "POST")),
    Rule("schedule", 30, 60, _path_suffix("/schedule", "POST")),
    # Upload and AI generation are expensive.
    Rule("upload", 20, 60, _prefix("/api/upload", frozenset({"POST"}))),
    Rule("ai", 20, 60, _prefix("/api/ai/", frozenset({"POST"}))),
    # Everything else under the API.
    Rule("api", 300, 60, _prefix("/api/")),
)

_MAX_TRACKED_KEYS = 50_000


class FixedWindowLimiter:
    def __init__(self, rules: tuple[Rule, ...] = DEFAULT_RULES, clock: Callable[[], float] = time.monotonic):
        self._rules = rules
        self._clock = clock
        self._lock = threading.Lock()
        self._windows: dict[tuple[str, str], tuple[float, int]] = {}

    def find_rule(self, method: str, path: str) -> Rule | None:
        for rule in self._rules:
            if rule.matches(method, path):
                return rule
        return None

    def hit(self, rule: Rule, client: str) -> tuple[bool, int]:
        """Records one request. Returns (allowed, retry_after_seconds)."""
        now = self._clock()
        key = (rule.name, client)
        with self._lock:
            if len(self._windows) > _MAX_TRACKED_KEYS:
                self._prune(now)
            start, count = self._windows.get(key, (now, 0))
            if now - start >= rule.window_seconds:
                start, count = now, 0
            if count >= rule.limit:
                retry_after = max(1, math.ceil(rule.window_seconds - (now - start)))
                return False, retry_after
            self._windows[key] = (start, count + 1)
            return True, 0

    def _prune(self, now: float) -> None:
        rules = {r.name: r.window_seconds for r in self._rules}
        expired = [k for k, (start, _) in self._windows.items() if now - start >= rules.get(k[0], 60)]
        for k in expired:
            del self._windows[k]


def client_key(request: Request) -> str:
    # uvicorn runs with --proxy-headers on Render, so client.host is the caller's address.
    return request.client.host if request.client else "unknown"


def install_rate_limit(app: FastAPI, limiter: FixedWindowLimiter) -> None:
    @app.middleware("http")
    async def _rate_limit(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        rule = limiter.find_rule(request.method, request.url.path)
        if rule is not None:
            allowed, retry_after = limiter.hit(rule, client_key(request))
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                    content={
                        "error": "Too many requests. Please wait a moment and try again.",
                        "code": "RATE_LIMITED",
                        "details": {"retry_after_seconds": retry_after},
                    },
                )
        return await call_next(request)
