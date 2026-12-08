"""A compliance audit that cannot run never lets an invoice through as clean."""

from unittest.mock import patch

import pytest

from backend.ingestion.pipeline import nodes
from backend.core.state import WorkflowState
from backend.ingestion.pipeline.routing import route_by_compliance_severity

STATE = {"document_id": "d1", "user_id": "user-a", "extracted_data": {}, "anomalies": []}


@pytest.fixture(autouse=True)
def audit_enabled():
    with patch.object(nodes.settings, "enable_compliance_audit", True):
        yield


def _failing_audit():
    return patch.object(nodes, "get_shared_neo4j_client", side_effect=RuntimeError("neo4j down"))


def _failing_audit_call():
    auditor = patch.object(nodes, "ContractComplianceAuditor")
    return auditor, patch.object(nodes, "get_shared_neo4j_client"), patch.object(nodes, "_dict_to_invoice")


@pytest.mark.parametrize("where", ["client", "audit_invoice"])
def test_audit_crash_marks_state_failed(where):
    if where == "client":
        with _failing_audit():
            update = nodes.compliance_audit_node(dict(STATE))
    else:
        auditor, client, to_invoice = _failing_audit_call()
        with auditor as auditor_cls, client, to_invoice:
            auditor_cls.return_value.audit_invoice.side_effect = RuntimeError("query failed")
            update = nodes.compliance_audit_node(dict(STATE))

    assert update["compliance_audit_failed"] is True
    assert update["risk_level"] == "critical"
    assert update["error_history"][0]["node"] == "compliance_audit"


def test_failed_audit_routes_to_quarantine():
    with _failing_audit():
        update = nodes.compliance_audit_node(dict(STATE))

    assert route_by_compliance_severity({**STATE, **update}) == "quarantine"


def test_quarantine_reason_names_failed_audit():
    result = nodes.quarantine_node(
        {**STATE, "compliance_audit_failed": True, "risk_level": "critical"}
    )

    assert "Compliance audit failed" in result["pause_reason"]


def test_clean_audit_still_routes_clean():
    assert route_by_compliance_severity({**STATE, "compliance_anomalies": []}) == "clean"


def test_successful_audit_does_not_duplicate_existing_anomalies():
    existing = [{"type": "price_spike", "severity": "low"}]
    with patch.object(nodes, "get_shared_neo4j_client"), patch.object(
        nodes, "ContractComplianceAuditor"
    ) as auditor_cls, patch.object(nodes, "_dict_to_invoice"):
        auditor_cls.return_value.audit_invoice.return_value = []
        update = nodes.compliance_audit_node({**STATE, "anomalies": existing})

    assert update["anomalies"] == []
    assert update["compliance_audit_failed"] is False


def test_workflow_state_keeps_compliance_fields():
    fields = WorkflowState.__annotations__
    assert "compliance_anomalies" in fields
    assert "compliance_audit_failed" in fields
