"""The API starts while ChromaDB is down; /health reports it instead of crashing."""

import importlib
import sys
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.core.outages import DependencyUnavailable

HEALTH = "backend.api.routers.health"


@pytest.fixture(autouse=True)
def _restore_health_module():
    """Put back whatever health module was loaded, so other tests see the real one."""
    original = sys.modules.get(HEALTH)
    yield
    if original is None:
        sys.modules.pop(HEALTH, None)
    else:
        sys.modules[HEALTH] = original


def _import_health_with_chroma(client_factory):
    sys.modules.pop(HEALTH, None)
    with patch("backend.vector.client.ChromaDBClient", client_factory):
        return importlib.import_module(HEALTH)


def _get_health(health, neo4j_factory=None):
    app = FastAPI()
    app.include_router(health.router)
    factory = neo4j_factory or Mock(return_value=Mock(verify_connectivity=Mock(return_value=True)))
    with patch.object(health, "Neo4jClient", factory):
        return TestClient(app).get("/health")


def test_api_imports_and_reports_chroma_down():
    down = Mock(side_effect=DependencyUnavailable("chroma down"))
    health = _import_health_with_chroma(down)

    response = _get_health(health)

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["services"]["chromadb"] is False


def test_chroma_coming_back_is_picked_up():
    up = Mock(verify_connectivity=Mock(return_value=True))
    factory = Mock(side_effect=[DependencyUnavailable("chroma down"), up])
    health = _import_health_with_chroma(factory)

    with patch.object(health, "ChromaDBClient", factory):
        first = _get_health(health).json()["services"]["chromadb"]
        too_soon = _get_health(health).json()["services"]["chromadb"]
        health._chroma_failed_at -= health.CHROMA_RETRY_SECONDS + 1
        later = _get_health(health).json()["services"]["chromadb"]

    assert (first, too_soon, later) == (False, False, True)
    assert factory.call_count == 2


def test_neo4j_driver_is_reused_and_closed_on_shutdown():
    up = Mock(verify_connectivity=Mock(return_value=True))
    health = _import_health_with_chroma(Mock(return_value=up))
    neo4j = Mock(verify_connectivity=Mock(return_value=True))
    factory = Mock(return_value=neo4j)

    for _ in range(3):
        assert _get_health(health, factory).json()["services"]["neo4j"] is True
    health.close_health_clients()

    assert factory.call_count == 1
    neo4j.close.assert_called_once()
    assert health._neo4j_client is None


def test_neo4j_driver_failure_reports_down():
    health = _import_health_with_chroma(Mock(return_value=Mock(verify_connectivity=Mock(return_value=True))))
    broken = Mock(side_effect=ValueError("bad neo4j uri"))

    body = _get_health(health, broken).json()

    assert body["status"] == "degraded"
    assert body["services"]["neo4j"] is False
