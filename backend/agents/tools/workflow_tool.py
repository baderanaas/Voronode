"""
WorkflowTool - Interact with document processing workflows.

Allows AI to read workflows: list quarantined items and check status.
Approving or rejecting a quarantined item is left to a person in the
Quarantine Queue page, so text the agent reads cannot approve an invoice.
"""

from datetime import datetime
from backend.core.logging import get_logger
from typing import Dict, Any, Optional

from backend.services.workflow_manager import get_shared_workflow_manager

logger = get_logger(__name__)


def _iso(value: Any) -> Any:
    """Postgres returns datetimes; tool results must be plain JSON values."""
    return value.isoformat() if isinstance(value, datetime) else value


class WorkflowTool:
    """
    Tool for interacting with the document processing workflow system.

    This tool allows the AI to:
    - List workflows that are paused for human review (quarantined)
    - Get the status of a specific workflow by its ID
    """

    def __init__(self):
        """Initialize the WorkflowTool."""
        self.workflow_manager = get_shared_workflow_manager()

    def run(
        self,
        query: str = "",
        action: str = "",
        context: Optional[Dict[str, Any]] = None,
        *,
        user_id: str,
    ) -> Dict[str, Any]:
        """
        Main entry point for the tool.

        Every action is limited to workflows owned by user_id.

        Args:
            query: User's original query
            action: The specific function to perform (format: "action_name|param1=value1|param2=value2")
                Supported actions:
                - "list_quarantined"
                - "get_status|workflow_id=<id>"
            context: Previous results for ReAct mode

        Returns:
            A dictionary containing the result of the action
        """
        logger.debug("workflow_tool_run", action=action[:100])

        if not user_id:
            raise ValueError("WorkflowTool requires user_id")

        # Parse action into command and parameters
        parsed = self._parse_action(action)
        command = parsed["command"]
        params = parsed["params"]

        if command == "list_quarantined":
            return self._get_quarantined_workflows(user_id)

        elif command == "get_status":
            if "workflow_id" not in params:
                return {
                    "error": "Missing 'workflow_id' for get_status action",
                    "status": "failed",
                }
            return self._get_workflow_status(params["workflow_id"], user_id)

        else:
            return {
                "error": f"Unsupported action '{command}'. Supported: list_quarantined, get_status",
                "status": "failed",
            }

    def _parse_action(self, action: str) -> Dict[str, Any]:
        """
        Parse action string into command and parameters.

        Format: "command|param1=value1|param2=value2"
        Example: "get_status|workflow_id=abc123"

        Args:
            action: Action string

        Returns:
            {"command": "get_status", "params": {"workflow_id": "abc123"}}
        """
        parts = action.split("|")
        command = parts[0].strip()
        params = {}

        last_key = None
        for part in parts[1:]:
            if "=" in part:
                key, value = part.split("=", 1)
                last_key = key.strip()
                params[last_key] = value
            elif last_key is not None:
                # Value contained a pipe character — re-join it
                params[last_key] += "|" + part

        return {"command": command, "params": params}

    def _get_quarantined_workflows(self, user_id: str) -> Dict[str, Any]:
        """Retrieve workflows awaiting human review."""
        try:
            workflows = self.workflow_manager.get_quarantined_workflows(user_id=user_id)

            if not workflows:
                return {
                    "status": "success",
                    "result": "There are no workflows awaiting review",
                    "count": 0,
                    "workflows": [],
                }

            # Simplify the output for the AI
            simplified_workflows = []
            for wf in workflows:
                state = wf.get("state", {})
                simplified_workflows.append({
                    "workflow_id": wf.get("document_id"),
                    "status": wf.get("status"),
                    "risk_level": state.get("risk_level"),
                    "pause_reason": state.get("pause_reason"),
                    "created_at": _iso(wf.get("created_at")),
                    "document_type": state.get("document_type"),
                    "extracted_data": state.get("extracted_data") or {},
                    "anomalies": state.get("anomalies", []),
                })

            logger.debug("workflow_tool_quarantined_list", count=len(simplified_workflows))

            return {
                "status": "success",
                "count": len(simplified_workflows),
                "workflows": simplified_workflows,
            }

        except Exception as e:
            logger.error("workflow_tool_get_quarantined_failed", error=str(e))
            return {
                "status": "failed",
                "error": "Failed to retrieve quarantined workflows",
            }

    def _get_workflow_status(self, workflow_id: str, user_id: str) -> Dict[str, Any]:
        """Get the status of one of user_id's workflows; others read as not found."""
        try:
            workflow = self.workflow_manager.get_workflow_status(workflow_id, user_id=user_id)

            if not workflow or workflow.get("user_id") != user_id:
                return {
                    "status": "failed",
                    "error": f"Workflow with ID '{workflow_id}' not found",
                }

            # Simplify workflow state for AI consumption
            state = workflow.get("state", {})
            simplified = {
                "workflow_id": workflow.get("document_id"),
                "status": workflow.get("status"),
                "created_at": _iso(workflow.get("created_at")),
                "updated_at": _iso(workflow.get("updated_at")),
                "document_type": state.get("document_type"),
                "current_node": state.get("current_node"),
                "risk_level": state.get("risk_level"),
                "paused": state.get("paused", False),
                "pause_reason": state.get("pause_reason"),
                "processing_time_ms": state.get("processing_time_ms"),
                "retry_count": state.get("retry_count", 0),
                "anomalies": state.get("anomalies", []),
            }

            logger.debug("workflow_tool_status_retrieved", workflow_id=workflow_id)

            return {
                "status": "success",
                "workflow": simplified,
            }

        except Exception as e:
            logger.error("workflow_tool_get_status_failed", workflow_id=workflow_id, error=str(e))
            return {
                "status": "failed",
                "error": f"Failed to get status for workflow '{workflow_id}'",
            }
