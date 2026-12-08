"""Workflows with no owner, or another owner, are invisible and cannot be resumed."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routers import workflows as workflows_router
from backend.auth.dependencies import get_current_user
from backend.storage.workflow_store import WorkflowStore

ROW = {
    "document_id": "d1",
    "status": "quarantined",
    "paused": True,
    "risk_level": "high",
    "retry_count": 0,
    "state": {"document_id": "d1", "paused": True},
    "created_at": "2026-01-01T00:00:00",
    "updated_at": "2026-01-01T00:00:00",
}


@pytest.fixture
def manager_with():
    """Build a WorkflowManager whose store holds one row with the given owner."""

    def build(owner):
        store = MagicMock()
        store.get_workflow.return_value = {**ROW, "user_id": owner}
        with patch(
            "backend.services.workflow_manager.compile_workflow_with_checkpoints"
        ) as compile_, patch("backend.services.workflow_manager.WorkflowStore", return_value=store):
            from backend.services.workflow_manager import WorkflowManager

            return WorkflowManager(), compile_.return_value

    return build


@pytest.mark.parametrize("owner", [None, "", "user-b"])
def test_status_hidden_unless_owned(manager_with, owner):
    manager, _ = manager_with(owner)
    assert manager.get_workflow_status("d1", user_id="user-a") is None


def test_status_visible_to_owner(manager_with):
    manager, _ = manager_with("user-a")
    assert manager.get_workflow_status("d1", user_id="user-a")["document_id"] == "d1"


@pytest.mark.parametrize("owner", [None, ""])
def test_ownerless_workflow_cannot_be_resumed(manager_with, owner):
    manager, graph = manager_with(owner)

    with pytest.raises(PermissionError):
        manager.resume_workflow("d1", {"approved": True}, user_id="user-a")

    graph.update_state.assert_not_called()
    graph.stream.assert_not_called()


@pytest.mark.parametrize("path", ["/api/workflows/d1/status", "/api/workflows/d1"])
@pytest.mark.parametrize("owner", [None, "user-b"])
def test_routes_return_404_for_ownerless_or_foreign(manager_with, owner, path):
    manager, _ = manager_with(owner)
    app = FastAPI()
    app.include_router(workflows_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}

    with patch.object(workflows_router, "get_workflow_manager", return_value=manager):
        response = TestClient(app).get(path)

    assert response.status_code == 404


@pytest.fixture
def pool():
    with patch("backend.storage.workflow_store.get_pool") as get_pool:
        yield get_pool.return_value.connection.return_value.__enter__.return_value


@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.save_workflow("d1", {"status": "processing"}, user_id=None),
        lambda s: s.get_all_quarantined(user_id=None),
        lambda s: s.get_all_by_status("completed", user_id=None),
        lambda s: s.get_all_workflows(user_id=None),
    ],
)
def test_store_refuses_to_run_without_owner(pool, call):
    with pytest.raises(ValueError, match="user_id"):
        call(WorkflowStore())
    pool.execute.assert_not_called()


def test_store_lists_only_the_owners_rows(pool):
    pool.execute.return_value.fetchall.return_value = []

    WorkflowStore().get_all_workflows(user_id="user-a")

    sql, params = pool.execute.call_args.args
    assert "user_id = %s" in sql
    assert params == ("user-a",)


@pytest.mark.parametrize("owner", [None, "user-b"])
def test_resume_route_returns_404_without_revealing_workflow(manager_with, owner):
    manager, graph = manager_with(owner)
    app = FastAPI()
    app.include_router(workflows_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}

    with patch.object(workflows_router, "get_workflow_manager", return_value=manager):
        response = TestClient(app).post("/api/workflows/d1/resume", json={"approved": True})

    assert response.status_code == 404
    assert response.json()["detail"] == "Workflow not found"
    graph.update_state.assert_not_called()


def test_resume_route_404_body_same_for_missing_and_foreign(manager_with):
    manager, _ = manager_with("user-b")
    app = FastAPI()
    app.include_router(workflows_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}

    with patch.object(workflows_router, "get_workflow_manager", return_value=manager):
        client = TestClient(app)
        foreign = client.post("/api/workflows/d1/resume", json={"approved": True})
        manager.store.get_workflow.return_value = None
        missing = client.post("/api/workflows/d1/resume", json={"approved": True})

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()


def test_execute_sync_refuses_to_run_without_owner(manager_with):
    manager, graph = manager_with("user-a")

    with pytest.raises(ValueError, match="user_id"):
        manager.execute_sync("invoice.pdf", user_id="")

    graph.stream.assert_not_called()


def test_store_delete_is_scoped_to_owner(pool):
    with pytest.raises(ValueError, match="user_id"):
        WorkflowStore().delete_workflow("d1", user_id="")
    pool.execute.assert_not_called()

    WorkflowStore().delete_workflow("d1", user_id="user-a")

    sql, params = pool.execute.call_args.args
    assert "AND user_id = %s" in sql
    assert params == ("d1", "user-a")


def test_workflow_tool_hides_foreign_row_even_if_manager_returns_it():
    with patch("backend.agents.tools.workflow_tool.get_shared_workflow_manager") as get_manager:
        from backend.agents.tools.workflow_tool import WorkflowTool

        tool = WorkflowTool()
    get_manager.return_value.get_workflow_status.return_value = {**ROW, "user_id": "user-b"}

    result = tool.run(action="get_status|workflow_id=d1", user_id="user-a")

    assert result["status"] == "failed"
    assert "workflow" not in result


def test_saving_keeps_the_existing_owner(pool):
    pool.execute.return_value.rowcount = 1

    WorkflowStore().save_workflow("d1", {"status": "processing"}, user_id="user-a")

    sql = pool.execute.call_args.args[0]
    update = sql.split("DO UPDATE SET", 1)[1]
    assert "user_id     = EXCLUDED.user_id" not in update
    assert "WHERE workflow_states.user_id = EXCLUDED.user_id" in update


def test_saving_another_users_document_is_refused(pool):
    pool.execute.return_value.rowcount = 0

    with pytest.raises(PermissionError):
        WorkflowStore().save_workflow("d1", {"status": "processing"}, user_id="user-b")
