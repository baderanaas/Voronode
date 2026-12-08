"""Settings refuse missing or published secrets."""

import pytest
from pydantic import ValidationError

from backend.core.config import Settings

STRONG_JWT = "Zq8vR2mN5tW1xK7pL4cH9bJ3fD6gS0yA-uE_iO"

BASE = {
    "groq_api_key": "g",
    "openai_api_key": "o",
    "gemini_api_key": "m",
    "neo4j_password": "a-strong-neo4j-password",
    "jwt_secret_key": STRONG_JWT,
    "database_url": "postgresql://app:a-long-db-password@db:5432/voronode",
}


def build(**overrides):
    """Settings from explicit values only; the developer's .env is ignored."""
    values = {**BASE, **overrides}
    return Settings(_env_file=None, **{k: v for k, v in values.items() if v is not None})


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("JWT_SECRET_KEY", "NEO4J_PASSWORD", "ENV", "DATABASE_URL", "JWT_ALGORITHM"):
        monkeypatch.delenv(name, raising=False)


def test_valid_settings_load():
    assert build().jwt_secret_key == STRONG_JWT


@pytest.mark.parametrize("field", ["jwt_secret_key", "neo4j_password", "database_url"])
def test_secret_has_no_default(field):
    with pytest.raises(ValidationError, match=field):
        build(**{field: None})


@pytest.mark.parametrize(
    "secret", ["change-me-in-production", "CHANGE-ME", "short-secret", "a" * 32, "ab" * 20, "change-me-use-a-long-random-string"]
)
def test_weak_jwt_secret_rejected(secret):
    with pytest.raises(ValidationError) as err:
        build(jwt_secret_key=secret)
    assert secret not in str(err.value)


def test_empty_neo4j_password_rejected_everywhere():
    with pytest.raises(ValidationError):
        build(neo4j_password="  ")


def test_jwt_algorithm_limited_to_hmac():
    with pytest.raises(ValidationError):
        build(jwt_algorithm="none")


def test_errors_never_echo_secret_values():
    with pytest.raises(ValidationError) as err:
        build(env="production", neo4j_password="voronode123")
    assert "voronode123" not in str(err.value)


def test_development_allows_local_docker_password():
    assert build(env="development", neo4j_password="voronode123").neo4j_password == "voronode123"


def test_env_defaults_to_production():
    """A deploy that forgets ENV gets the production checks, not dev ones."""
    assert build().env == "production"
    with pytest.raises(ValidationError):
        build(neo4j_password="voronode123")


@pytest.mark.parametrize(
    "overrides",
    [
        {"neo4j_password": "voronode123"},
        {"database_url": "postgresql://postgres:postgres@localhost:5432/voronode"},
        {"database_url": "postgresql://app:password@db:5432/voronode"},
        {"database_url": "postgresql://app@db:5432/voronode"},
        {"neo4j_password": "short-pw"},
    ],
)
def test_production_rejects_default_credentials(overrides):
    with pytest.raises(ValidationError):
        build(env="production", **overrides)


def test_production_accepts_strong_credentials():
    assert build(env="production").env == "production"
