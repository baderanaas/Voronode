"""Only short, plain correlation IDs from callers are trusted."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from voronode_logging import CorrelationMiddleware
from voronode_logging.middleware import get_correlation_id


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(CorrelationMiddleware)

    @app.get("/id")
    def current_id():
        return {"id": get_correlation_id()}

    return TestClient(app)


def test_plain_id_is_kept(client):
    response = client.get("/id", headers={"X-Correlation-ID": "req-abc_123.4:5"})

    assert response.json()["id"] == "req-abc_123.4:5"
    assert response.headers["X-Correlation-ID"] == "req-abc_123.4:5"


@pytest.mark.parametrize("bad", [
    "x" * 65,
    "<script>alert(1)</script>",
    "abc def",
    "id\twith\ttabs",
    "fake log line",
])
def test_unsafe_id_is_replaced(client, bad):
    response = client.get("/id", headers={"X-Correlation-ID": bad})

    replaced = response.json()["id"]
    assert replaced != bad
    assert replaced.startswith("req-")
    assert response.headers["X-Correlation-ID"] == replaced


def test_missing_id_is_minted(client):
    assert client.get("/id").json()["id"].startswith("req-")
