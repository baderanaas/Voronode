"""
Upload Agent - Document ingestion engine.

Executes document upload steps from an upload_plan produced by PlannerAgent.
Handles InvoiceUploadTool, ContractUploadTool, and BudgetUploadTool.

No ReAct mode needed — uploads are deterministic, one-pass operations.
"""

from backend.core.logging import get_logger
import time
from typing import Dict, Any, List, Optional

logger = get_logger(__name__)


class UploadAgent:
    """
    Agent that executes document upload tools based on plan.

    Responsibilities:
    1. Initialize the three upload tools
    2. Execute steps sequentially from upload_plan
    3. Collect results in the same format as ExecutorAgent.execute_one_way()
    """

    def __init__(self):
        """Initialize UploadAgent with the three document ingestion tools."""
        self.tools: Dict[str, Any] = {}
        self._initialize_tools()

    def _initialize_tools(self):
        """Load the three upload tools."""
        try:
            from backend.agents.tools.invoice_upload_tool import InvoiceUploadTool
            self.tools["InvoiceUploadTool"] = InvoiceUploadTool()
        except ImportError:
            logger.warning("InvoiceUploadTool not available")

        try:
            from backend.agents.tools.contract_upload_tool import ContractUploadTool
            self.tools["ContractUploadTool"] = ContractUploadTool()
        except ImportError:
            logger.warning("ContractUploadTool not available")

        try:
            from backend.agents.tools.budget_upload_tool import BudgetUploadTool
            self.tools["BudgetUploadTool"] = BudgetUploadTool()
        except ImportError:
            logger.warning("BudgetUploadTool not available")


    def execute(
        self,
        plan: Dict[str, Any],
        user_query: str,
        *,
        user_id: str,
        uploaded_files: Dict[str, str],
    ) -> Dict[str, Any]:
        """
        Execute all upload steps from plan sequentially.

        Args:
            plan: Upload plan from Planner (contains "steps" list)
            user_query: Original user query for context
            user_id: Authenticated user who owns the uploaded documents
            uploaded_files: file_id -> server path for files saved by this request.
                Steps reference files only by id; anything else is refused, and each
                file is processed at most once. The caller owns these files and must
                delete them afterwards; neither this agent nor the tools delete them.

        Returns:
            Same structure as ExecutorAgent.execute_one_way():
            {
                "results": [...],
                "status": "success" | "pending_review" | "partial" | "failure",
                "metadata": {
                    "execution_mode": "upload",
                    "execution_time": 1.2,
                    "steps_completed": 2,
                    "steps_total": 2,
                    "tools_used": ["InvoiceUploadTool", "ContractUploadTool"]
                }
            }
        """
        steps = plan.get("steps", [])
        logger.debug("upload_agent_execute_started", steps=len(steps))

        results: List[Dict[str, Any]] = []
        start_time = time.time()
        consumed: set = set()

        for idx, step in enumerate(steps):
            tool_name = step.get("tool", "")
            action = step.get("action", "")

            logger.debug("upload_agent_step", step=idx + 1, tool=tool_name)

            tool = self.tools.get(tool_name)
            if not tool:
                results.append({
                    "step": idx + 1,
                    "tool": tool_name,
                    "action": action,
                    "error": f"Tool '{tool_name}' not found in UploadAgent",
                    "status": "failed",
                })
                continue

            file_path = self._resolve_file(action, uploaded_files)
            if file_path is not None and file_path in consumed:
                logger.warning("upload_agent_duplicate_file_ref", step=idx + 1, tool=tool_name)
                results.append({
                    "step": idx + 1,
                    "tool": tool_name,
                    "action": action,
                    "error": "This file was already processed by an earlier step",
                    "status": "failed",
                })
                continue
            if file_path is None:
                logger.warning("upload_agent_unknown_file_ref", step=idx + 1, tool=tool_name)
                results.append({
                    "step": idx + 1,
                    "tool": tool_name,
                    "action": action,
                    "error": "Step does not reference a file uploaded with this request",
                    "status": "failed",
                })
                continue

            consumed.add(file_path)
            try:
                result = tool.run(
                    query=user_query, action=action, user_id=user_id, file_path=file_path
                )
                step_status = result.get("status", "success")
                step_result = {
                    "step": idx + 1,
                    "tool": tool_name,
                    "action": action,
                    "result": result,
                    "status": step_status,
                }
                results.append(step_result)

                if step_status == "success":
                    logger.debug("upload_agent_step_success", step=idx + 1, tool=tool_name)
                elif step_status == "quarantined":
                    logger.warning("upload_agent_step_quarantined", step=idx + 1, tool=tool_name)
                else:
                    logger.warning(
                        "upload_agent_step_failed",
                        step=idx + 1,
                        tool=tool_name,
                        error=result.get("error"),
                    )

            except Exception as e:
                logger.error(
                    "upload_agent_step_exception",
                    step=idx + 1,
                    tool=tool_name,
                    error=str(e),
                )
                results.append({
                    "step": idx + 1,
                    "tool": tool_name,
                    "action": action,
                    "error": f"Unexpected error in {tool_name}: {e}",
                    "status": "failed",
                })

        execution_time = time.time() - start_time

        # A quarantined document was processed but is waiting for human review,
        # not stored: "success" means every document was stored.
        processed_count = sum(1 for r in results if r["status"] in ("success", "quarantined"))
        quarantined_count = sum(1 for r in results if r["status"] == "quarantined")
        if not results or processed_count == 0:
            overall_status = "failure"
        elif processed_count < len(results):
            overall_status = "partial"
        elif quarantined_count:
            overall_status = "pending_review"
        else:
            overall_status = "success"

        logger.debug(
            "upload_agent_execute_complete",
            status=overall_status,
            steps_completed=processed_count,
            steps_total=len(results),
            execution_time=execution_time,
        )

        return {
            "results": results,
            "status": overall_status,
            "metadata": {
                "execution_mode": "upload",
                "execution_time": execution_time,
                "steps_completed": processed_count,
                "steps_total": len(results),
                "tools_used": [step.get("tool") for step in steps],
            },
        }

    @staticmethod
    def _resolve_file(action: str, uploaded_files: Dict[str, str]) -> Optional[str]:
        """
        Map the step's "process|file_id=<id>" reference to a path saved by this request.

        Returns None for unknown ids, raw paths, or any other command.
        """
        parts = [p.strip() for p in action.split("|")]
        if not parts or parts[0] != "process":
            return None
        params = dict(p.split("=", 1) for p in parts[1:] if "=" in p)
        file_id = params.get("file_id", "").strip()
        return uploaded_files.get(file_id)
