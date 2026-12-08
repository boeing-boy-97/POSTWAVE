"""API rate limiting and security headers."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.security.rate_limit import DEFAULT_RULES, FixedWindowLimiter, Rule, install_rate_limit


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _app(limiter: FixedWindowLimiter) -> FastAPI:
    app = FastAPI()
    install_rate_limit(app, limiter)

    @app.post("/api/auth/signin")
    def signin() -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/api/auth/me")
    def me() -> dict[str, str]:
        return {"ok": "yes"}

    @app.post("/api/workspaces/w1/posts/p1/publish-now")
    def publish() -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/static-page")
    def page() -> dict[str, str]:
        return {"ok": "yes"}

    return app


def _rules(limit: int) -> tuple[Rule, ...]:
    return (Rule("auth", limit, 60, lambda m, p: m == "POST" and p.startswith("/api/auth/")),)


def test_sign_in_is_blocked_after_the_limit_with_a_stable_json_error():
    clock = FakeClock()
    client = TestClient(_app(FixedWindowLimiter(_rules(3), clock=clock)))
    for _ in range(3):
        assert client.post("/api/auth/signin", json={}).status_code == 200
    blocked = client.post("/api/auth/signin", json={})
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "60"
    body = blocked.json()
    assert body["code"] == "RATE_LIMITED"
    assert body["details"]["retry_after_seconds"] == 60
    assert "Traceback" not in blocked.text


def test_window_resets_after_it_expires():
    clock = FakeClock()
    client = TestClient(_app(FixedWindowLimiter(_rules(1), clock=clock)))
    assert client.post("/api/auth/signin", json={}).status_code == 200
    assert client.post("/api/auth/signin", json={}).status_code == 429
    clock.now += 61
    assert client.post("/api/auth/signin", json={}).status_code == 200


def test_session_check_on_page_load_is_not_limited_by_the_auth_rule():
    clock = FakeClock()
    limiter = FixedWindowLimiter(DEFAULT_RULES, clock=clock)
    client = TestClient(_app(limiter))
    for _ in range(50):
        assert client.get("/api/auth/me").status_code == 200


def test_publish_now_has_its_own_stricter_bucket():
    clock = FakeClock()
    limiter = FixedWindowLimiter(DEFAULT_RULES, clock=clock)
    client = TestClient(_app(limiter))
    url = "/api/workspaces/w1/posts/p1/publish-now"
    statuses = [client.post(url).status_code for _ in range(31)]
    assert statuses[:30] == [200] * 30
    assert statuses[30] == 429


def test_static_routes_are_not_limited():
    clock = FakeClock()
    client = TestClient(_app(FixedWindowLimiter(_rules(1), clock=clock)))
    for _ in range(10):
        assert client.get("/static-page").status_code == 200


def test_limits_are_per_client_key():
    clock = FakeClock()
    limiter = FixedWindowLimiter(_rules(1), clock=clock)
    rule = limiter.find_rule("POST", "/api/auth/signin")
    assert rule is not None
    assert limiter.hit(rule, "1.1.1.1") == (True, 0)
    assert limiter.hit(rule, "1.1.1.1")[0] is False
    assert limiter.hit(rule, "2.2.2.2") == (True, 0)


def test_health_is_never_limited():
    limiter = FixedWindowLimiter(DEFAULT_RULES)
    rule = limiter.find_rule("GET", "/api/health")
    assert rule is not None and rule.name == "health"
    for _ in range(100):
        assert limiter.hit(rule, "render-probe") == (True, 0)


@pytest.mark.parametrize("path", ["/api/upload", "/api/ai/generate"])
def test_upload_and_ai_have_stricter_limits_than_general_api(path):
    limiter = FixedWindowLimiter(DEFAULT_RULES)
    rule = limiter.find_rule("POST", path)
    assert rule is not None
    assert rule.limit < 300


def test_security_headers_are_present_on_api_responses(monkeypatch):
    from app.main import create_app

    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    client = TestClient(create_app(), raise_server_exceptions=False)
    response = client.get("/api/does-not-exist")
    assert response.status_code == 404
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "Strict-Transport-Security" not in response.headers  # test env is not production
