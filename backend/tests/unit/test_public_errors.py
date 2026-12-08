"""500 responses never carry exception text; they carry a log reference."""

from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routers import analytics, chat, workflows
from backend.auth.dependencies import get_current_user
from voronode_logging import CorrelationMiddleware

SECRET = "bolt://secret-host:7687 password=hunter2"
REFERENCE = "req-test-123"


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(CorrelationMiddleware)
    for module in (analytics, chat, workflows):
        app.include_router(module.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}
    return TestClient(app, headers={"X-Correlation-ID": REFERENCE})


def _assert_hidden(text):
    assert "secret-host" not in text
    assert "hunter2" not in text
    assert REFERENCE in text


def test_analytics_failure_hides_the_exception(client):
    analytics._dashboard_cache.invalidate("user-a")
    with patch.object(analytics, "get_shared_neo4j_client", side_effect=RuntimeError(SECRET)):
        response = client.get("/api/analytics/dashboard")

    assert response.status_code == 500
    _assert_hidden(response.text)


@pytest.mark.parametrize("method, path, call", [
    ("get", "/api/workflows/quarantined", "get_quarantined_workflows"),
    ("get", "/api/workflows", "list_workflows"),
    ("get", "/api/workflows/d1", "get_workflow_details"),
    ("get", "/api/workflows/d1/status", "get_workflow_status"),
    ("post", "/api/workflows/d1/resume", "resume_workflow"),
])
def test_workflow_failures_hide_the_exception(client, method, path, call):
    manager = Mock()
    for name in ("get_quarantined_workflows", "list_workflows", "get_workflow_details",
                 "get_workflow_status", "resume_workflow", "get_workflow"):
        getattr(manager, name).side_effect = RuntimeError(SECRET)
    manager.store.get_workflow.side_effect = RuntimeError(SECRET)
    manager.store.list_workflows.side_effect = RuntimeError(SECRET)
    manager.store.get_quarantined_workflows.side_effect = RuntimeError(SECRET)

    with patch.object(workflows, "get_workflow_manager", return_value=manager):
        kwargs = {"json": {"approved": False}} if method == "post" else {}
        response = getattr(client, method)(path, **kwargs)

    assert response.status_code == 500
    _assert_hidden(response.text)


def _broken_graph():
    graph = MagicMock()
    graph.invoke.side_effect = RuntimeError(SECRET)
    graph.stream.side_effect = RuntimeError(SECRET)
    return graph


@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream"])
def test_chat_failure_hides_the_exception(client, path):
    mem0 = MagicMock(search=AsyncMock(return_value=""), add_turn=AsyncMock())
    with patch.object(chat, "create_multi_agent_graph", side_effect=_broken_graph), \
         patch.object(chat, "Mem0Client", return_value=mem0), \
         patch.object(chat, "ConversationStore"):
        response = client.post(path, data={"message": "hi"})

    _assert_hidden(response.text)



def test_resume_value_error_does_not_echo_its_message(client):
    manager = Mock()
    manager.resume_workflow.side_effect = ValueError(SECRET)

    with patch.object(workflows, "get_workflow_manager", return_value=manager):
        response = client.post("/api/workflows/d1/resume", json={"approved": False})

    assert response.status_code == 404
    assert "secret-host" not in response.text
