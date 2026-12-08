"""Postgres storage for workflow states."""

import json
from typing import Optional, List, Dict, Any

from backend.core.logging import get_logger
from backend.core.db import get_pool

logger = get_logger(__name__)


def _require_owner(user_id: Optional[str]) -> None:
    """Refuse to write or list workflows without an owner; NULL rows would leak."""
    if not user_id:
        raise ValueError("user_id is required for workflow storage")


class WorkflowStore:
    """Postgres-based persistence for workflow states."""

    def __init__(self, db_path: Optional[str] = None):
        # db_path ignored — kept for backwards compatibility
        pass

    def save_workflow(
        self,
        document_id: str,
        state: Dict[str, Any],
        *,
        user_id: str,
    ):
        """Save or update workflow state; every row must have an owner.

        An existing row keeps its owner: saving another user's document_id
        raises PermissionError instead of taking the row over.
        """
        _require_owner(user_id)
        with get_pool().connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO workflow_states
                    (document_id, user_id, status, paused, risk_level, retry_count, state_json, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (document_id) DO UPDATE SET
                    status      = EXCLUDED.status,
                    paused      = EXCLUDED.paused,
                    risk_level  = EXCLUDED.risk_level,
                    retry_count = EXCLUDED.retry_count,
                    state_json  = EXCLUDED.state_json,
                    updated_at  = NOW()
                WHERE workflow_states.user_id = EXCLUDED.user_id
                """,
                (
                    document_id,
                    user_id,
                    state.get("status", "processing"),
                    state.get("paused", False),
                    state.get("risk_level"),
                    state.get("retry_count", 0),
                    json.dumps(state),
                ),
            )
            if cursor.rowcount == 0:
                raise PermissionError("Workflow not found")
        logger.debug("workflow_state_saved", document_id=document_id, status=state.get("status"))

    def get_workflow(self, document_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve workflow state by document ID."""
        with get_pool().connection() as conn:
            row = conn.execute(
                "SELECT * FROM workflow_states WHERE document_id = %s",
                (document_id,),
            ).fetchone()
        if row:
            return {
                "document_id": row["document_id"],
                "user_id": row["user_id"],
                "status": row["status"],
                "paused": row["paused"],
                "risk_level": row["risk_level"],
                "retry_count": row["retry_count"],
                "state": json.loads(row["state_json"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        return None

    def get_all_quarantined(self, *, user_id: str) -> List[Dict[str, Any]]:
        """Get user_id's workflows with paused=TRUE."""
        _require_owner(user_id)
        with get_pool().connection() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_states WHERE paused = TRUE AND user_id = %s "
                "ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
        workflows = [
            {
                "document_id": row["document_id"],
                "status": row["status"],
                "risk_level": row["risk_level"],
                "retry_count": row["retry_count"],
                "state": json.loads(row["state_json"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]
        logger.debug("quarantined_workflows_retrieved", count=len(workflows))
        return workflows

    def get_all_by_status(self, status: str, *, user_id: str) -> List[Dict[str, Any]]:
        """Get user_id's workflows with a specific status."""
        _require_owner(user_id)
        with get_pool().connection() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_states WHERE status = %s AND user_id = %s "
                "ORDER BY updated_at DESC",
                (status, user_id),
            ).fetchall()
        return [
            {
                "document_id": row["document_id"],
                "user_id": row["user_id"],
                "status": row["status"],
                "paused": row["paused"],
                "risk_level": row["risk_level"],
                "retry_count": row["retry_count"],
                "state": json.loads(row["state_json"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def get_all_workflows(self, *, user_id: str) -> List[Dict[str, Any]]:
        """Get all of user_id's workflows regardless of status."""
        _require_owner(user_id)
        with get_pool().connection() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_states WHERE user_id = %s ORDER BY updated_at DESC",
                (user_id,),
            ).fetchall()
        return [
            {
                "document_id": row["document_id"],
                "user_id": row["user_id"],
                "status": row["status"],
                "paused": row["paused"],
                "risk_level": row["risk_level"],
                "retry_count": row["retry_count"],
                "state": json.loads(row["state_json"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def delete_workflow(self, document_id: str, *, user_id: str):
        """Delete one of user_id's workflow states."""
        _require_owner(user_id)
        with get_pool().connection() as conn:
            conn.execute(
                "DELETE FROM workflow_states WHERE document_id = %s AND user_id = %s",
                (document_id, user_id),
            )
        logger.debug("workflow_state_deleted", document_id=document_id)
