"""High-level workflow execution and management service."""

import threading
import uuid
import time
from pathlib import Path
from typing import Dict, Any, List, Optional
from backend.core.logging import get_logger

from backend.ingestion.pipeline.invoice_workflow import compile_workflow_with_checkpoints
from backend.services import document_review
from backend.storage.workflow_store import WorkflowStore
from backend.core.config import settings

logger = get_logger(__name__)


class NothingToApprove(ValueError):
    """Approval was requested for a workflow that has no extracted invoice."""


class WorkflowManager:
    """Manages LangGraph workflow execution and state."""

    def __init__(self):
        """Initialize workflow manager with compiled graph and storage."""
        self.workflow = compile_workflow_with_checkpoints()
        self.store = WorkflowStore()

    def execute_sync(self, pdf_path: Path, document_type: str = "invoice", *, user_id: str) -> Dict[str, Any]:
        """
        Execute workflow synchronously (blocking).

        Args:
            pdf_path: Path to PDF file
            document_type: Type of document (invoice, contract, etc.)

        Returns:
            Final workflow state
        """
        if not user_id:
            raise ValueError("user_id is required to run a workflow")

        document_id = str(uuid.uuid4())
        start_time = time.time()

        logger.debug(
            "workflow_execution_started",
            document_id=document_id,
            pdf_path=str(pdf_path),
        )

        # Initialize workflow state
        initial_state = {
            "document_id": document_id,
            "document_path": str(pdf_path),
            "document_type": document_type,
            "user_id": user_id,
            "raw_text": None,
            "extracted_data": None,
            "validation_results": [],
            "anomalies": [],
            "critic_feedback": None,
            "retry_count": 0,
            "max_retries": settings.workflow_max_retries,
            "graph_updated": False,
            "risk_level": "unknown",
            "final_report": None,
            "status": "processing",
            "paused": False,
            "pause_reason": None,
            "human_feedback": None,
            "error_history": [],
            "processing_time_ms": 0,
            "neo4j_id": None,
            "extraction_confidence": None,
            "current_node": None,
        }

        # Execute workflow with checkpointing
        config = {"configurable": {"thread_id": document_id}}

        try:
            final_state = None
            current_node = None

            # Stream through workflow states
            for state_update in self.workflow.stream(initial_state, config):
                if state_update:
                    # LangGraph returns {node_name: state_updates}
                    current_node = list(state_update.keys())[0] if state_update else "unknown"

                    logger.debug(
                        "workflow_state_update",
                        document_id=document_id,
                        current_node=current_node,
                    )

            # Get the final accumulated state from the workflow
            # This contains ALL fields, not just the last node's updates
            final_state_snapshot = self.workflow.get_state(config)
            if final_state_snapshot and final_state_snapshot.values:
                final_state = dict(final_state_snapshot.values)

                # Ensure document_id and current_node are present
                final_state["document_id"] = document_id
                final_state["current_node"] = current_node

                # Persist final state
                self.store.save_workflow(document_id, final_state, user_id=user_id)

            # Calculate total processing time
            processing_time_ms = int((time.time() - start_time) * 1000)

            if final_state:
                # Add processing time
                final_state["processing_time_ms"] = processing_time_ms

                logger.debug(
                    "workflow_execution_complete",
                    document_id=document_id,
                    status=final_state.get("status"),
                    processing_time_ms=processing_time_ms,
                    current_node=final_state.get("current_node"),
                )

                return final_state
            else:
                raise RuntimeError("Workflow completed with no final state")

        except Exception as e:
            processing_time_ms = int((time.time() - start_time) * 1000)

            error_state = {
                **initial_state,
                "document_id": document_id,  # Ensure document_id is present
                "status": "failed",
                "error_history": [
                    {
                        "node": "workflow_manager",
                        "error": str(e),
                        "timestamp": time.time(),
                    }
                ],
                "processing_time_ms": processing_time_ms,
            }

            self.store.save_workflow(document_id, error_state, user_id=user_id)

            logger.error(
                "workflow_execution_failed",
                document_id=document_id,
                error=str(e),
            )

            return error_state

    def resume_workflow(
        self, document_id: str, human_feedback: Dict[str, Any], *, user_id: str
    ) -> Dict[str, Any]:
        """
        Resume paused workflow with human corrections.

        Args:
            document_id: Document ID of quarantined workflow
            human_feedback: Human corrections/approval

        Returns:
            Final workflow state after resumption
        """
        logger.debug(
            "workflow_resume_started",
            document_id=document_id,
            feedback=human_feedback,
        )

        # Load existing state
        if not user_id:
            raise ValueError("user_id is required to resume a workflow")

        stored = self.store.get_workflow(document_id)
        stored_user_id = stored.get("user_id") if stored else None
        if not stored or stored_user_id != user_id:
            raise PermissionError("Workflow not found")

        state = stored["state"]
        state["user_id"] = state.get("user_id") or stored_user_id or user_id

        # Check if workflow is actually paused
        if not state.get("paused"):
            raise ValueError(f"Workflow is not paused: {document_id}")

        # Contracts and budgets have no LangGraph run to continue.
        if state.get("document_type", "invoice") in document_review.REVIEWABLE_TYPES:
            return {
                **document_review.resume_document(
                    self.store, document_id, state, human_feedback, owner_id=stored_user_id
                ),
                "document_id": document_id,
            }

        # Apply human feedback
        # graph_insert_failed is reset so a later quarantine reports its own reason.
        updates = {"human_feedback": human_feedback, "paused": False, "graph_insert_failed": False}

        # Handle approval
        if human_feedback.get("approved") and not state.get("extracted_data"):
            raise NothingToApprove(
                "This invoice was never extracted; send corrections or reject it"
            )
        if human_feedback.get("approved"):
            # Override anomalies and risk level if approved
            updates["risk_level"] = "low"
            updates["compliance_audit_failed"] = False

            logger.debug(
                "workflow_approved_by_human",
                document_id=document_id,
            )
        elif human_feedback.get("corrections"):
            # Apply corrections to extracted_data
            corrections = human_feedback["corrections"]
            updates["extracted_data"] = {**(state.get("extracted_data") or {}), **corrections}

            # Reset retry count to allow re-validation
            updates["retry_count"] = 0

            logger.debug(
                "workflow_corrections_applied",
                document_id=document_id,
                corrections=corrections,
            )
        else:
            updates["status"] = "rejected"

        # Resume execution from quarantine checkpoint
        config = {"configurable": {"thread_id": document_id}}

        try:
            current_node = None
            self._record_review(config, state, updates)

            # Continue workflow from quarantine
            for state_update in self.workflow.stream(None, config):
                if state_update:
                    current_node = list(state_update.keys())[0] if state_update else "unknown"

            # Get the final accumulated state
            final_state_snapshot = self.workflow.get_state(config)
            if final_state_snapshot and final_state_snapshot.values:
                final_state = dict(final_state_snapshot.values)
                final_state["document_id"] = document_id
                final_state["current_node"] = current_node

                # Save final state (preserve original owner)
                self.store.save_workflow(document_id, final_state, user_id=stored_user_id)

                logger.debug(
                    "workflow_resume_complete",
                    document_id=document_id,
                    final_status=final_state.get("status"),
                    current_node=current_node,
                )

                return final_state
            else:
                # Fallback to original state
                state["document_id"] = document_id
                state["current_node"] = current_node
                return state

        except Exception as e:
            logger.error(
                "workflow_resume_failed",
                document_id=document_id,
                error=str(e),
            )

            error_state = {
                **state,
                "status": "failed",
                "error_history": state.get("error_history", []) + [
                    {
                        "node": "workflow_resume",
                        "error": str(e),
                        "timestamp": time.time(),
                    }
                ],
            }

            self.store.save_workflow(document_id, error_state, user_id=stored_user_id)

            return error_state

    def _record_review(
        self, config: Dict[str, Any], stored_state: Dict[str, Any], updates: Dict[str, Any]
    ) -> None:
        """Write the reviewer's decision as the quarantine node's output.

        The run then continues from quarantine instead of restarting. Only the
        changed fields are written, so append-only fields such as anomalies are
        not re-added. A thread with no checkpoint (saved before checkpointing)
        is seeded with the stored state first.
        """
        snapshot = self.workflow.get_state(config)
        values = updates
        if not (snapshot and snapshot.values):
            values = {**stored_state, **updates}
        self.workflow.update_state(config, values, as_node="quarantine")

    def get_workflow_status(self, document_id: str, *, user_id: str) -> Optional[Dict[str, Any]]:
        """
        Get current workflow state, if user_id owns it.

        Args:
            document_id: Document ID
            user_id: Caller; workflows with no owner or another owner read as missing

        Returns:
            Workflow state or None if not found or not owned
        """
        stored = self.store.get_workflow(document_id)
        if not stored or not user_id or stored.get("user_id") != user_id:
            return None
        return stored

    def get_quarantined_workflows(self, *, user_id: str) -> List[Dict[str, Any]]:
        """
        Get all workflows awaiting human review, scoped to the given user.

        Args:
            user_id: Only workflows owned by this user are returned.

        Returns:
            List of quarantined workflow states
        """
        return self.store.get_all_quarantined(user_id=user_id)

    def get_workflows_by_status(self, status: str, *, user_id: str) -> List[Dict[str, Any]]:
        """
        Get all workflows with a specific status, scoped to the given user.

        Args:
            status: Workflow status
            user_id: Only workflows owned by this user are returned.

        Returns:
            List of workflow states
        """
        return self.store.get_all_by_status(status, user_id=user_id)

    def list_workflows(self, status: Optional[str] = None, limit: int = 100, *, user_id: str) -> List[Dict[str, Any]]:
        """
        List user_id's workflows, optionally filtered by status.

        Args:
            status: Optional status filter
            limit: Maximum number of workflows to return
            user_id: Only workflows owned by this user are returned.

        Returns:
            List of workflow states
        """
        if status:
            workflows = self.store.get_all_by_status(status, user_id=user_id)
        else:
            workflows = self.store.get_all_workflows(user_id=user_id)

        # Sort by created_at descending (newest first)
        workflows.sort(key=lambda w: w.get("created_at", ""), reverse=True)

        # Apply limit
        return workflows[:limit]


_shared_manager: Optional[WorkflowManager] = None
_shared_manager_lock = threading.Lock()


def get_shared_workflow_manager() -> WorkflowManager:
    """The process-wide WorkflowManager, built on first use.

    The workflows router and WorkflowTool share it, so the graph is compiled
    and the checkpoint tables are set up once. A failed build is not cached.
    """
    global _shared_manager
    with _shared_manager_lock:
        if _shared_manager is None:
            _shared_manager = WorkflowManager()
        return _shared_manager
