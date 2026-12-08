"""Hold contract and budget uploads for human review when validation flags them.

Invoices go through the LangGraph ingestion workflow. Contracts and budgets have
no workflow: an upload with validation warnings is saved here as a quarantined
row in workflow_states instead of being written to Neo4j. It then appears in
the same quarantine queue as invoices. A reviewer approves it (the document is
stored) or rejects it (nothing is stored).
"""

import uuid
from typing import Any, Dict, Iterable, List

from backend.core.logging import get_logger

logger = get_logger(__name__)

REVIEWABLE_TYPES = ("contract", "budget")


class CorrectionsNotSupported(ValueError):
    """Corrections were sent for a document type that can only be approved or rejected."""


def clean_warnings(warnings: Any) -> List[str]:
    """Keep real warning text; drop blanks and echoed prompt placeholders."""
    if isinstance(warnings, str):
        warnings = [warnings]
    if not isinstance(warnings, (list, tuple)):
        return []
    cleaned = []
    for w in warnings:
        text = str(w).strip() if w is not None else ""
        if not text or (text.startswith("<") and text.endswith(">")):
            continue
        cleaned.append(text)
    return cleaned


def store_document(document_type: str, payload: Dict[str, Any], *, user_id: str) -> str:
    """Write a contract or budget payload to Neo4j and return its stored id."""
    from backend.core.models import Budget, BudgetLine, Contract
    from backend.services.graph_builder import GraphBuilder

    if document_type == "contract":
        return GraphBuilder().insert_contract(Contract(**payload["contract"]), user_id=user_id)
    if document_type == "budget":
        lines = [BudgetLine(**line) for line in payload["budget_lines"]]
        return GraphBuilder().insert_budget(Budget(**payload["budget"]), lines, user_id=user_id)
    raise ValueError(f"Unsupported document type: {document_type}")


def quarantine_document(
    document_type: str,
    payload: Dict[str, Any],
    warnings: Iterable[str],
    *,
    user_id: str,
) -> Dict[str, Any]:
    """Save a flagged document for review instead of storing it.

    payload must already be JSON-ready (model_dump(mode="json")), because
    approval rebuilds the models from it after the upload's file is gone.
    """
    from backend.storage.workflow_store import WorkflowStore

    if document_type not in REVIEWABLE_TYPES:
        raise ValueError(f"Unsupported document type: {document_type}")

    warnings = list(warnings)
    document_id = str(uuid.uuid4())
    reason = f"{len(warnings)} validation warning(s) need review"
    state = {
        "document_id": document_id,
        "document_type": document_type,
        "user_id": user_id,
        "status": "quarantined",
        "paused": True,
        "pause_reason": reason,
        "quarantine_reason": reason,
        "risk_level": "medium",
        "retry_count": 0,
        "extracted_data": payload,
        "anomalies": [
            {"type": f"{document_type}_validation", "severity": "medium", "message": w}
            for w in warnings
        ],
        "human_feedback": None,
        "neo4j_id": None,
        "error_history": [],
    }
    WorkflowStore().save_workflow(document_id, state, user_id=user_id)
    logger.warning(
        "document_quarantined",
        document_id=document_id,
        document_type=document_type,
        warnings=len(warnings),
    )
    return state


def hold_or_store(
    document_type: str,
    payload: Dict[str, Any],
    warnings: Any,
    *,
    user_id: str,
    details: Dict[str, Any],
    label: str,
) -> Dict[str, Any]:
    """Quarantine a flagged upload, or store a clean one, and return the tool result.

    payload: JSON-ready models (model_dump(mode="json")), as store_document reads them.
    details: type-specific fields to report (ids, names, amounts).
    label: how the summary names the document, e.g. "Contract CON-1 with Acme".
    """
    warnings = clean_warnings(warnings)
    if warnings:
        state = quarantine_document(document_type, payload, warnings, user_id=user_id)
        return {**quarantined_result(state, label), **details, "warnings": warnings}

    stored_id = store_document(document_type, payload, user_id=user_id)
    logger.debug("document_stored", document_type=document_type, stored_id=stored_id)
    return {
        "status": "success",
        **details,
        "warnings": warnings,
        "summary": f"{label} processed and stored (ID: {stored_id}).",
    }


def quarantined_result(state: Dict[str, Any], label: str) -> Dict[str, Any]:
    """The upload tool result for a document held for review (same keys as invoices)."""
    document_id = state["document_id"]
    reason = state["pause_reason"]
    return {
        "status": "quarantined",
        "document_id": document_id,
        "requires_review": True,
        "anomaly_count": len(state["anomalies"]),
        "quarantine_reason": reason,
        "summary": (
            f"{label} was quarantined for human review and has not been stored "
            f"(workflow ID: {document_id}). Reason: {reason}."
        ),
    }


def resume_document(
    store, document_id: str, state: Dict[str, Any], human_feedback: Dict[str, Any], *, owner_id: str
) -> Dict[str, Any]:
    """Apply a reviewer's decision to a quarantined contract or budget.

    Approve stores the document; reject stores nothing. Corrections are refused,
    with or without approval: these types have no re-validation step to run
    them through. If storing fails, the document stays quarantined so the
    reviewer can approve it again.
    """
    approved = bool(human_feedback.get("approved"))
    if human_feedback.get("corrections"):
        raise CorrectionsNotSupported(
            "Corrections are not supported for contracts or budgets; approve or reject it"
        )

    state = {**state, "paused": False, "human_feedback": human_feedback}

    if not approved:
        state["status"] = "rejected"
    else:
        try:
            state["neo4j_id"] = store_document(
                state["document_type"], state["extracted_data"], user_id=owner_id
            )
            state["status"] = "completed"
        except Exception as e:
            logger.error("document_store_failed", document_id=document_id, error=str(e))
            reason = "Storing the approved document failed; approve again to retry"
            state.update(
                status="quarantined", paused=True, pause_reason=reason, quarantine_reason=reason
            )
            state["error_history"] = (state.get("error_history") or []) + [
                {"node": "store_document", "error": str(e)}
            ]

    store.save_workflow(document_id, state, user_id=owner_id)
    logger.debug(
        "document_review_applied",
        document_id=document_id,
        document_type=state.get("document_type"),
        status=state["status"],
    )
    return state
