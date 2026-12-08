"""Browsers get CORS headers only for configured origins.

The Streamlit frontend calls the API from its server, so by default no
origin is allowed; CORS_ALLOWED_ORIGINS opts specific origins in.
"""

import importlib

import pytest
from fastapi.testclient import TestClient

from backend.api import main
from backend.core.config import settings


@pytest.fixture
def app_with_origins(monkeypatch):
    def build(origins):
        monkeypatch.setattr(settings, "cors_allowed_origins", origins)
        return TestClient(importlib.reload(main).app)

    yield build
    monkeypatch.undo()
    importlib.reload(main)


def _preflight(client, origin):
    return client.options(
        "/api/health",
        headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
    )


def test_no_origin_is_allowed_by_default(app_with_origins):
    client = app_with_origins([])

    response = client.get("/", headers={"Origin": "https://evil.example"})

    assert "access-control-allow-origin" not in response.headers
    assert "access-control-allow-origin" not in _preflight(client, "https://evil.example").headers


def test_only_configured_origins_are_allowed(app_with_origins):
    client = app_with_origins(["https://app.example"])

    allowed = _preflight(client, "https://app.example")
    other = _preflight(client, "https://evil.example")

    assert allowed.headers["access-control-allow-origin"] == "https://app.example"
    assert "access-control-allow-credentials" not in allowed.headers
    assert "access-control-allow-origin" not in other.headers
