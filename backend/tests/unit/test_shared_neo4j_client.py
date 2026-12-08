"""API routers share one Neo4j driver instead of opening one per request."""

from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routers import analytics, graph, health
from backend.auth.dependencies import get_current_user
from backend.graph import client as graph_client


@pytest.fixture
def driver():
    """A fake Neo4jClient class; the shared slot is emptied before and after."""
    graph_client.close_shared_neo4j_client()
    instance = Mock()
    instance.run_query.return_value = []
    instance.run_read_query.return_value = []
    instance.verify_connectivity.return_value = True
    factory = Mock(return_value=instance)
    with patch.object(graph_client, "Neo4jClient", factory):
        yield factory, instance
        graph_client.close_shared_neo4j_client()


@pytest.fixture
def api():
    app = FastAPI()
    for module in (analytics, graph, health):
        app.include_router(module.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}
    return TestClient(app)


def test_routers_reuse_one_driver_until_shutdown(driver, api):
    factory, instance = driver
    chroma = Mock(return_value=True)

    with patch.object(health, "_chroma_reachable", chroma):
        for _ in range(2):
            analytics._dashboard_cache.invalidate("user-a")
            graph._stats_cache.invalidate("user-a")
            assert api.get("/api/analytics/dashboard").status_code == 200
            assert api.get("/api/graph/stats").status_code == 200
            assert api.post("/api/graph/query", json={"name": "Invoices and Line Items"}).status_code == 200
            assert api.get("/api/health").json()["services"]["neo4j"] is True

    assert factory.call_count == 1
    instance.close.assert_not_called()

    graph_client.close_shared_neo4j_client()
    instance.close.assert_called_once()
    assert graph_client.get_shared_neo4j_client() is instance
    assert factory.call_count == 2


def test_tools_and_graph_builder_share_the_driver(driver):
    from backend.agents.tools import cypher_query_tool
    from backend.agents.tools.compliance_check_tool import ComplianceCheckTool
    from backend.agents.tools.graph_explorer_tool import GraphExplorerTool
    from backend.services.graph_builder import GraphBuilder

    factory, instance = driver
    with patch.object(cypher_query_tool, "GroqClient"):
        users = [
            cypher_query_tool.CypherQueryTool(),
            GraphExplorerTool(),
            ComplianceCheckTool(),
            GraphBuilder(),
            GraphBuilder(),
        ]

    assert all(u.neo4j_client is instance for u in users)
    assert factory.call_count == 1
    instance.close.assert_not_called()
