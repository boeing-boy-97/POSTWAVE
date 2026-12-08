"""Startup configuration checks. Production must refuse unsafe values, and development keeps working."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings

GOOD_KEY = "k1:" + "ab" * 32
BASE = {
    "database_url": "postgresql+psycopg://u:p@h:5432/db",
    "jwt_secret": "x" * 40 + "-rand-9f3a1c",
    "encryption_keys": GOOD_KEY,
    "encryption_active_key_id": "k1",
}


def _settings(**overrides):
    return Settings(_env_file=None, **{**BASE, **overrides})


def test_development_accepts_localhost_defaults():
    s = _settings(app_env="development")
    assert s.frontend_url.startswith("http://localhost")


def test_production_requires_https_public_urls():
    with pytest.raises(ValidationError, match="https"):
        _settings(app_env="production", frontend_url="http://app.example.com", public_api_url="https://api.example.com")


def test_production_rejects_localhost_urls():
    with pytest.raises(ValidationError, match="localhost"):
        _settings(app_env="production", frontend_url="https://localhost", public_api_url="https://api.example.com")


def test_production_rejects_placeholder_jwt_secret():
    with pytest.raises(ValidationError, match="placeholder"):
        _settings(
            app_env="production",
            frontend_url="https://app.example.com",
            public_api_url="https://api.example.com",
            jwt_secret="REPLACE_WITH_RANDOM_32_PLUS_CHARS_XXXX",
        )


def test_production_accepts_a_proper_configuration():
    s = _settings(
        app_env="production", frontend_url="https://app.example.com", public_api_url="https://api.example.com"
    )
    assert s.app_env == "production"
