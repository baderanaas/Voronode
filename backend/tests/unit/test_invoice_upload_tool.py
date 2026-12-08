"""Chat invoice uploads must go through the ingestion workflow (audit + quarantine)."""

from unittest.mock import Mock, patch

import pytest

from backend.agents.tools.invoice_upload_tool import InvoiceUploadTool

MANAGER = "backend.services.workflow_manager.get_shared_workflow_manager"


def _run(final_state, tmp_path):
    f = tmp_path / "inv.pdf"
    f.write_bytes(b"%PDF-1.4")
    manager = Mock()
    manager.execute_sync.return_value = final_state
    with patch(MANAGER, return_value=manager):
        result = InvoiceUploadTool().run(
            action="process|file_id=file_1", user_id="user-a", file_path=str(f)
        )
    return result, manager, f


def _state(**overrides):
    state = {
        "document_id": "doc-1",
        "extracted_data": {"invoice_number": "INV-1", "total_amount": "1200.50"},
        "anomalies": [],
        "risk_level": "low",
        "neo4j_id": None,
        "status": "completed",
    }
    state.update(overrides)
    return state


def test_runs_the_workflow_for_the_owner(tmp_path):
    result, manager, f = _run(_state(neo4j_id="neo-1"), tmp_path)

    args, kwargs = manager.execute_sync.call_args
    assert str(args[0]) == str(f)
    assert args[1] == "invoice"
    assert kwargs["user_id"] == "user-a"
    assert result["status"] == "success"
    assert result["invoice_id"] == "neo-1"
    assert result["amount"] == 1200.50
    assert result["requires_review"] is False


def test_completed_without_a_stored_id_is_a_failure(tmp_path):
    # Defensive: never report an invoice as stored without its Neo4j id.
    result, _, _ = _run(_state(status="completed", neo4j_id=None, graph_updated=False), tmp_path)

    assert result["status"] == "failed"
    assert "invoice_id" not in result


def test_quarantined_invoice_is_reported_as_not_stored(tmp_path):
    state = _state(
        status="quarantined",
        paused=True,
        risk_level="high",
        anomalies=[{"type": "price_mismatch"}],
        pause_reason="High risk level: high (includes 1 compliance violations)",
    )

    result, _, _ = _run(state, tmp_path)

    assert result["status"] == "quarantined"
    assert result["requires_review"] is True
    assert result["document_id"] == "doc-1"
    assert "invoice_id" not in result
    assert "not been stored" in result["summary"]
    assert "compliance violations" in result["quarantine_reason"]
    assert result["anomaly_count"] == 1


@pytest.mark.parametrize("status", ["failed", "rejected", None])
def test_failed_workflow_hides_internal_errors(status, tmp_path):
    state = _state(
        status=status,
        error_history=[{"node": "extract_text", "error": f"cannot read {tmp_path}"}],
    )

    result, _, f = _run(state, tmp_path)

    assert result["status"] == "failed"
    assert str(tmp_path) not in result["error"]
    assert f.exists()
