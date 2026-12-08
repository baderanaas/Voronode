"""
BudgetUploadTool - Extract and store an Excel/CSV budget.

Used by UploadAgent to process budget files provided via temp path.
"""

from backend.core.logging import get_logger
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional

logger = get_logger(__name__)


class BudgetUploadTool:
    """
    Tool that runs the full budget ingestion pipeline:
    Excel/CSV → extract → validate → Neo4j

    Action format: "process|file_id=<id>"; UploadAgent resolves the id to file_path.
    """

    def run(
        self,
        query: str = "",
        action: str = "",
        context: Optional[Dict[str, Any]] = None,
        *,
        user_id: str,
        file_path: str,
    ) -> Dict[str, Any]:
        """
        Execute the budget upload pipeline.

        Args:
            query: Original user query (for context)
            action: "process|file_id=<id>" (informational; the file comes from file_path)
            context: Unused (upload is one-pass)
            user_id: Owner of the stored document
            file_path: Server path of a file this request saved, resolved by UploadAgent

        Returns:
            Dict with status, budget_id, project_name, total_allocated, summary
        """
        logger.debug("budget_upload_tool_run", action=action[:100])

        if not file_path:
            return {"status": "failed", "error": "No uploaded file supplied"}

        return self._process_budget(file_path, user_id)


    def _process_budget(
        self, file_path: str, user_id: str
    ) -> Dict[str, Any]:
        """Run the full budget ingestion pipeline."""
        path = Path(file_path)
        try:
            # --- Step 1: Extract and validate ---
            from backend.ingestion.budget_extractor import BudgetExtractor
            extractor = BudgetExtractor()
            budget_data = extractor.extract_and_validate(path)

            # --- Step 2: Build models ---
            from backend.core.models import Budget, BudgetLine
            budget = Budget(
                id=(
                    budget_data["budget_id"]
                    if "budget_id" in budget_data
                    else budget_data["project_id"] + "-BUD-001"
                ),
                project_id=budget_data["project_id"],
                project_name=budget_data["project_name"],
                total_allocated=budget_data["metadata"]["total_allocated"],
                total_spent=budget_data["metadata"]["total_spent"],
                total_remaining=(
                    budget_data["metadata"]["total_allocated"]
                    - budget_data["metadata"]["total_spent"]
                ),
                line_count=budget_data["metadata"]["line_count"],
                extracted_at=datetime.fromisoformat(
                    budget_data["metadata"]["extracted_at"]
                ),
                validation_warnings=budget_data["metadata"]["validation_warnings"],
            )
            budget_lines = [
                BudgetLine(**line_data)
                for line_data in budget_data["budget_lines"]
            ]

            # --- Step 3: Insert into Neo4j ---
            from backend.services.graph_builder import GraphBuilder
            graph_builder = GraphBuilder()
            budget_id = graph_builder.insert_budget(budget, budget_lines, user_id=user_id)

            summary = (
                f"Budget for {budget.project_name} with total allocation of "
                f"${float(budget.total_allocated):,.2f} processed and stored (ID: {budget_id})."
            )
            if budget.validation_warnings:
                summary += f" {len(budget.validation_warnings)} validation warning(s) noted."

            logger.debug(
                "budget_upload_tool_success",
                budget_id=budget_id,
                project_name=budget.project_name,
            )

            return {
                "status": "success",
                "budget_id": budget.id,
                "project_id": budget.project_id,
                "project_name": budget.project_name,
                "total_allocated": float(budget.total_allocated),
                "total_spent": float(budget.total_spent),
                "line_count": budget.line_count,
                "summary": summary,
            }

        except Exception as e:
            logger.error("budget_upload_tool_failed", file_path=file_path, error=str(e))
            return {
                "status": "failed",
                "error": f"Could not process the uploaded budget ({type(e).__name__})",
            }
