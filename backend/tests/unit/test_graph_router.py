"""Unit tests for the named-query graph endpoint."""

from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routers import graph
from backend.auth.dependencies import get_current_user


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(graph.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {
        "id": "user-a",
        "username": "alice",
    }
    return TestClient(app)


@pytest.fixture
def neo4j():
    instance = Mock()
    instance.run_read_query.return_value = [{"i": {"id": "inv-1"}}]
    with patch.object(graph, "get_shared_neo4j_client", return_value=instance):
        yield instance


def test_list_queries_returns_named_queries(client):
    response = client.get("/api/graph/queries")

    assert response.status_code == 200
    assert response.json()["queries"] == list(graph.NAMED_QUERIES)


def test_named_query_runs_read_only_with_caller_user_id(client, neo4j):
    response = client.post(
        "/api/graph/query", json={"name": "Invoices and Line Items"}
    )

    assert response.status_code == 200
    assert response.json() == {"records": [{"i": {"id": "inv-1"}}], "count": 1}
    neo4j.run_read_query.assert_called_once_with(
        graph.NAMED_QUERIES["Invoices and Line Items"],
        parameters={"user_id": "user-a"},
    )
    neo4j.run_query.assert_not_called()
    neo4j.close.assert_not_called()


def test_unknown_query_name_returns_404(client, neo4j):
    response = client.post("/api/graph/query", json={"name": "MATCH (n) DETACH DELETE n"})

    assert response.status_code == 404
    neo4j.run_read_query.assert_not_called()


def test_raw_cypher_body_is_rejected(client, neo4j):
    response = client.post(
        "/api/graph/query", json={"query": "MATCH (n) DETACH DELETE n"}
    )

    assert response.status_code == 422
    neo4j.run_read_query.assert_not_called()


@pytest.mark.parametrize("name", list(graph.NAMED_QUERIES))
def test_every_named_query_is_scoped_to_user(name):
    cypher = graph.NAMED_QUERIES[name]

    assert "i.user_id = $user_id" in cypher
    for keyword in ("CREATE", "MERGE", "DELETE", "SET ", "REMOVE", "LOAD CSV", "CALL"):
        assert keyword not in cypher.upper()


@pytest.mark.parametrize("name", list(graph.NAMED_QUERIES))
def test_scoped_aliases_and_neighbours_are_bound_to_user(name):
    import re

    cypher = graph.NAMED_QUERIES[name]
    assert "n.user_id IS NULL OR" not in cypher
    if "(n)" in cypher:
        assert "(n:Contractor OR n:Project OR n:LineItem) AND n.user_id IS NULL" in cypher
    for alias, label in re.findall(r"\((\w+):(\w+)", cypher):
        if label in {"Invoice", "Contract", "Budget", "BudgetLine"}:
            assert f"{alias}.user_id = $user_id" in cypher, (name, alias)
    for alias in re.findall(r"\((\w+)\)", cypher):
        assert f"{alias}.user_id = $user_id" in cypher, (name, alias)


def test_query_failure_hides_internal_error(client, neo4j):
    neo4j.run_read_query.side_effect = RuntimeError("bolt://secret-host refused")

    response = client.post("/api/graph/query", json={"name": "Invoices and Line Items"})

    assert response.status_code == 500
    assert "secret-host" not in response.text
    neo4j.close.assert_not_called()


def test_stats_are_scoped_read_only_and_keep_shared_client(client, neo4j):
    graph._stats_cache.invalidate("user-a")
    neo4j.run_read_query.side_effect = [
        [{"label": "Invoice", "count": 3}],
        [{"contractor_count": 2, "line_item_count": 5, "project_count": 1}],
        [{"count": 9}],
    ]

    response = client.get("/api/graph/stats")

    assert response.status_code == 200
    body = response.json()
    assert body["invoice_count"] == 3
    assert body["line_item_count"] == 5
    assert body["total_nodes"] == 11
    assert body["total_relationships"] == 9
    shared_cypher = neo4j.run_read_query.call_args_list[1].args[0]
    assert "HAS_CONTRACT" in shared_cypher and "HAS_BUDGET" in shared_cypher
    for call in neo4j.run_read_query.call_args_list:
        assert "$user_id" in call.args[0]
        assert call.kwargs["parameters"] == {"user_id": "user-a"}
    neo4j.run_query.assert_not_called()
    neo4j.close.assert_not_called()


def test_stats_failure_hides_internal_error(client, neo4j):
    graph._stats_cache.invalidate("user-a")
    neo4j.run_read_query.side_effect = RuntimeError("bolt://secret-host")

    response = client.get("/api/graph/stats")

    assert response.status_code == 500
    assert "secret-host" not in response.text
    neo4j.close.assert_not_called()
