"""Browsers get CORS headers only for configured origins.

The Streamlit frontend calls the API from its server, so by default no
origin is allowed; CORS_ALLOWED_ORIGINS opts specific origins in.
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import main


def _client(origins):
    app = FastAPI()
    app.get("/ping")(lambda: {"ok": True})
    main.add_cors(app, origins)
    return TestClient(app)


def _preflight(client, origin):
    return client.options(
        "/ping",
        headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
    )


def test_no_origin_is_allowed_by_default():
    client = _client([])

    response = client.get("/ping", headers={"Origin": "https://evil.example"})

    assert "access-control-allow-origin" not in response.headers
    assert "access-control-allow-origin" not in _preflight(client, "https://evil.example").headers


def test_only_configured_origins_are_allowed():
    client = _client(["https://app.example"])

    allowed = _preflight(client, "https://app.example")
    other = _preflight(client, "https://evil.example")

    assert allowed.headers["access-control-allow-origin"] == "https://app.example"
    assert "access-control-allow-credentials" not in allowed.headers
    assert "access-control-allow-origin" not in other.headers

