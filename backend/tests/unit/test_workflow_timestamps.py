"""Workflow endpoints serve the datetimes Postgres returns instead of failing with 500."""

from datetime import datetime, timezone
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routers import workflows as workflows_router
from backend.auth.dependencies import get_current_user

CREATED = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
UPDATED = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
ROW = {
    "document_id": "d1",
    "status": "quarantined",
    "paused": True,
    "risk_level": "high",
    "retry_count": 1,
    "state": {"document_id": "d1", "anomalies": [], "pause_reason": "risk"},
    "created_at": CREATED,
    "updated_at": UPDATED,
}


def _get(path, manager):
    app = FastAPI()
    app.include_router(workflows_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}
    with patch.object(workflows_router, "get_workflow_manager", return_value=manager):
        return TestClient(app).get(path)


def test_quarantined_list_serves_postgres_datetimes():
    response = _get("/api/workflows/quarantined", Mock(get_quarantined_workflows=Mock(return_value=[ROW])))

    assert response.status_code == 200
    assert response.json()[0]["created_at"] == "2026-12-01T09:30:00Z"


def test_status_serves_postgres_datetimes():
    response = _get("/api/workflows/d1/status", Mock(get_workflow_status=Mock(return_value=ROW)))

    assert response.status_code == 200
    assert response.json()["updated_at"] == "2026-12-02T10:00:00Z"
