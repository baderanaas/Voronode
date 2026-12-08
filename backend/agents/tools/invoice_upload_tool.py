"""
InvoiceUploadTool - Run a PDF invoice through the ingestion workflow.

Used by UploadAgent to process invoice files provided via temp path.
"""

from backend.core.logging import get_logger
from pathlib import Path
from typing import Dict, Any, Optional

logger = get_logger(__name__)


class InvoiceUploadTool:
    """
    Tool that runs an uploaded invoice through the ingestion workflow:
    extract → validate → compliance audit → store, or quarantine for review.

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
        Execute the invoice upload pipeline.

        Args:
            query: Original user query (for context)
            action: "process|file_id=<id>" (informational; the file comes from file_path)
            context: Unused (upload is one-pass)
            user_id: Owner of the stored document
            file_path: Server path of a file this request saved, resolved by UploadAgent

        Returns:
            Dict with status (success | quarantined | failed), document_id,
            invoice_id (when stored), invoice_number, amount, requires_review, summary
        """
        logger.debug("invoice_upload_tool_run", action=action[:100])

        if not file_path:
            return {"status": "failed", "error": "No uploaded file supplied"}

        return self._process_invoice(file_path, user_id)


    def _process_invoice(
        self, file_path: str, user_id: str
    ) -> Dict[str, Any]:
        """Run the invoice through the ingestion workflow and report its outcome.

        The workflow extracts, validates and audits the invoice against its
        contract. It stores the invoice only when the risk is acceptable;
        otherwise it quarantines it for human review.
        """
        try:
            from backend.services.workflow_manager import get_shared_workflow_manager

            final_state = get_shared_workflow_manager().execute_sync(
                Path(file_path), "invoice", user_id=user_id
            )
        except Exception as e:
            logger.error("invoice_upload_tool_failed", file_path=file_path, error=str(e))
            return {
                "status": "failed",
                "error": f"Could not process the uploaded invoice ({type(e).__name__})",
            }

        return _summarize_workflow(final_state)


def _summarize_workflow(state: Dict[str, Any]) -> Dict[str, Any]:
    """Map a finished workflow state to the tool's result dict."""
    document_id = state.get("document_id")
    data = state.get("extracted_data") or {}
    invoice_number = data.get("invoice_number")
    amount = _as_float(data.get("amount"))
    risk_level = state.get("risk_level")
    # Compliance anomalies are merged into "anomalies" by the audit node.
    anomaly_count = len(state.get("anomalies") or [])
    status = state.get("status")

    label = f"Invoice {invoice_number}" if invoice_number else "The invoice"
    if amount is not None:
        label += f" for ${amount:,.2f}"

    invoice_id = state.get("neo4j_id")
    # The workflow finalizes even when the graph insert fails; only a stored id counts.
    if status == "completed" and invoice_id:
        summary = f"{label} processed and stored (ID: {invoice_id})."
        if anomaly_count:
            summary += f" {anomaly_count} anomaly(ies) noted (risk level: {risk_level})."
        logger.debug("invoice_upload_tool_success", document_id=document_id, invoice_id=invoice_id)
        return {
            "status": "success",
            "document_id": document_id,
            "invoice_id": invoice_id,
            "invoice_number": invoice_number,
            "amount": amount,
            "risk_level": risk_level,
            "requires_review": False,
            "anomaly_count": anomaly_count,
            "summary": summary,
        }

    if status == "quarantined":
        reason = state.get("pause_reason") or "Manual review required"
        logger.warning("invoice_upload_tool_quarantined", document_id=document_id, reason=reason)
        return {
            "status": "quarantined",
            "document_id": document_id,
            "invoice_number": invoice_number,
            "amount": amount,
            "risk_level": risk_level,
            "requires_review": True,
            "anomaly_count": anomaly_count,
            "quarantine_reason": reason,
            "summary": (
                f"{label} was quarantined for human review and has not been stored "
                f"(workflow ID: {document_id}). Reason: {reason}."
            ),
        }

    logger.error("invoice_upload_tool_workflow_failed", document_id=document_id, status=status)
    return {
        "status": "failed",
        "document_id": document_id,
        "error": "Could not process the uploaded invoice",
    }


def _as_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None
