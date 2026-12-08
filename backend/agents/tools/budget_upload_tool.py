"""
BudgetUploadTool - Extract an Excel/CSV budget and store it, or hold it for review.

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
    Excel/CSV → extract → validate → Neo4j, or quarantine for review when validation warns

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
            Dict with status (success | quarantined | failed), budget_id,
            project_name, total_allocated, summary; document_id when quarantined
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

            from backend.services import document_review
            warnings = document_review.clean_warnings(budget.validation_warnings)
            budget.validation_warnings = warnings
            details = {
                "budget_id": budget.id,
                "project_id": budget.project_id,
                "project_name": budget.project_name,
                "total_allocated": float(budget.total_allocated),
                "total_spent": float(budget.total_spent),
                "line_count": budget.line_count,
            }

            # --- Step 3: Hold for review when validation warns ---
            if warnings:
                state = document_review.quarantine_document(
                    "budget",
                    {
                        "budget": budget.model_dump(mode="json"),
                        "budget_lines": [line.model_dump(mode="json") for line in budget_lines],
                    },
                    warnings,
                    user_id=user_id,
                )
                label = f"Budget for {budget.project_name}"
                return {
                    **document_review.quarantined_result(state, label),
                    **details,
                    "warnings": warnings,
                }

            # --- Step 4: Insert into Neo4j ---
            from backend.services.graph_builder import GraphBuilder
            graph_builder = GraphBuilder()
            budget_id = graph_builder.insert_budget(budget, budget_lines, user_id=user_id)

            summary = (
                f"Budget for {budget.project_name} with total allocation of "
                f"${float(budget.total_allocated):,.2f} processed and stored (ID: {budget_id})."
            )

            logger.debug(
                "budget_upload_tool_success",
                budget_id=budget_id,
                project_name=budget.project_name,
            )

            return {"status": "success", **details, "summary": summary}

        except Exception as e:
            logger.error("budget_upload_tool_failed", file_path=file_path, error=str(e))
            return {
                "status": "failed",
                "error": f"Could not process the uploaded budget ({type(e).__name__})",
            }
