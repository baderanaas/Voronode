"""
ContractUploadTool - Extract a PDF contract and store it, or hold it for review.

Used by UploadAgent to process contract files provided via temp path.
"""

from backend.core.logging import get_logger
from pathlib import Path
from typing import Dict, Any, Optional

logger = get_logger(__name__)


class ContractUploadTool:
    """
    Tool that runs the full contract ingestion pipeline:
    PDF → extract → validate → Neo4j, or quarantine for review when validation warns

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
        Execute the contract upload pipeline.

        Args:
            query: Original user query (for context)
            action: "process|file_id=<id>" (informational; the file comes from file_path)
            context: Unused (upload is one-pass)
            user_id: Owner of the stored document
            file_path: Server path of a file this request saved, resolved by UploadAgent

        Returns:
            Dict with status (success | quarantined | failed), contract_id,
            contractor_name, value, summary; document_id when quarantined
        """
        logger.debug("contract_upload_tool_run", action=action[:100])

        if not file_path:
            return {"status": "failed", "error": "No uploaded file supplied"}

        return self._process_contract(file_path, user_id)


    def _process_contract(
        self, file_path: str, user_id: str
    ) -> Dict[str, Any]:
        """Run the full contract ingestion pipeline."""
        path = Path(file_path)
        try:
            # --- Step 1: Extract ---
            from backend.ingestion.contract_extractor import ContractExtractor
            extractor = ContractExtractor()
            raw_text = extractor._extract_text_from_pdf(path)
            contract_data = extractor.structure_contract(raw_text)

            # --- Step 2: Validate ---
            warnings = extractor.validate_extracted_contract(contract_data)
            contract = extractor._build_contract_model(contract_data, warnings)

            from backend.services import document_review
            warnings = document_review.clean_warnings(warnings)
            details = {
                "contract_id": contract.id,
                "contractor_name": contract.contractor_name,
                "project_name": contract.project_name,
                "value": float(contract.value),
                "warnings": warnings,
            }

            # --- Step 3: Hold for review when validation warns ---
            if warnings:
                state = document_review.quarantine_document(
                    "contract",
                    {"contract": contract.model_dump(mode="json")},
                    warnings,
                    user_id=user_id,
                )
                label = f"Contract {contract.id} with {contract.contractor_name}"
                return {**document_review.quarantined_result(state, label), **details}

            # --- Step 4: Insert into Neo4j ---
            from backend.services.graph_builder import GraphBuilder
            graph_builder = GraphBuilder()
            contract_id = graph_builder.insert_contract(contract, user_id=user_id)

            summary = (
                f"Contract {contract.id} with {contract.contractor_name} "
                f"for ${contract.value:,.2f} processed and stored."
            )

            logger.debug(
                "contract_upload_tool_success",
                contract_id=contract_id,
                contractor_name=contract.contractor_name,
            )

            return {"status": "success", **details, "summary": summary}

        except Exception as e:
            logger.error("contract_upload_tool_failed", file_path=file_path, error=str(e))
            return {
                "status": "failed",
                "error": f"Could not process the uploaded contract ({type(e).__name__})",
            }
