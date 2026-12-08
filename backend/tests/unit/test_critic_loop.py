"""The extraction retry loop always ends: failures count against max_retries."""

from unittest.mock import Mock, patch

import pytest

from langgraph.checkpoint.memory import MemorySaver

from backend.ingestion.pipeline import invoice_workflow, nodes


def _run(structure_results, critic_error=RuntimeError("groq down"), validate=None):
    """Run the real graph up to quarantine with fake I/O at both ends."""
    extractor = Mock()
    extractor.structure_invoice.side_effect = structure_results
    critic_llm = Mock()
    critic_llm.extract_json.side_effect = critic_error

    calls = []

    def track(name, fn):
        def run(state):
            calls.append(name)
            return fn(state)

        return run

    fakes = {
        "extract_text_node": track("extract_text", lambda s: {"raw_text": "invoice text"}),
        "structure_invoice_node": track("structure_invoice", nodes.structure_invoice_node),
        "critic_agent_node": track("critic", nodes.critic_agent_node),
        "validate_invoice_node": track(
            "validate",
            validate or (lambda s: {"risk_level": "medium", "anomalies": [{"type": "x"}]}),
        ),
        "quarantine_node": track("quarantine", lambda s: {"status": "quarantined"}),
    }
    with patch.multiple(invoice_workflow, **fakes), \
         patch.object(nodes, "InvoiceExtractor", return_value=extractor), \
         patch.object(nodes, "GroqClient", return_value=critic_llm):
        graph = invoice_workflow.create_invoice_workflow_graph().compile(
            checkpointer=MemorySaver()
        )
        final = graph.invoke(
            {"document_id": "doc-1", "user_id": "user-a", "file_path": "x.pdf",
             "retry_count": 0, "max_retries": 3},
            {"configurable": {"thread_id": "t"}, "recursion_limit": 50},
        )
    return final, calls, extractor


def test_failing_extraction_and_critic_end_in_quarantine():
    final, calls, extractor = _run(RuntimeError("groq down"))

    assert final["status"] == "quarantined"
    assert calls.count("critic") == 3
    assert extractor.structure_invoice.call_count == 4


def test_failed_retry_does_not_revalidate_stale_data():
    good = {"invoice_number": "INV-1"}
    final, calls, _ = _run([good, RuntimeError("groq down"), RuntimeError("groq down"),
                            RuntimeError("groq down")])

    assert final["status"] == "quarantined"
    assert calls.count("validate") == 1


def test_resume_route_handles_workflow_whose_extraction_failed():
    """A quarantined invoice that never extracted has extracted_data None."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.api.routers import workflows as workflows_router
    from backend.auth.dependencies import get_current_user

    manager = Mock()
    manager.resume_workflow.return_value = {"status": "rejected", "extracted_data": None}
    app = FastAPI()
    app.include_router(workflows_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}

    with patch.object(workflows_router, "get_workflow_manager", return_value=manager):
        response = TestClient(app).post("/api/workflows/d1/resume", json={"approved": False})

    assert response.status_code == 200
    assert response.json()["invoice_number"] is None


def test_approving_a_workflow_with_no_extracted_invoice_is_refused():
    """Approval would insert nothing into the graph; the reviewer must correct or reject."""
    from backend.services.workflow_manager import NothingToApprove, WorkflowManager

    store = Mock()
    store.get_workflow.return_value = {
        "user_id": "user-a",
        "state": {"document_id": "d1", "paused": True, "extracted_data": None},
    }
    with patch("backend.services.workflow_manager.compile_workflow_with_checkpoints"), \
         patch("backend.services.workflow_manager.WorkflowStore", return_value=store):
        manager = WorkflowManager()

    with pytest.raises(NothingToApprove):
        manager.resume_workflow("d1", {"approved": True}, user_id="user-a")
    manager.workflow.stream.assert_not_called()


def test_resume_route_returns_409_for_approval_without_data():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.api.routers import workflows as workflows_router
    from backend.auth.dependencies import get_current_user
    from backend.services.workflow_manager import NothingToApprove

    manager = Mock()
    manager.resume_workflow.side_effect = NothingToApprove("never extracted")
    app = FastAPI()
    app.include_router(workflows_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}

    with patch.object(workflows_router, "get_workflow_manager", return_value=manager):
        response = TestClient(app).post("/api/workflows/d1/resume", json={"approved": True})

    assert response.status_code == 409


def _validate_with(found):
    """Real validate node; each run reports the next anomaly list in *found*."""
    runs = iter(found)

    def validate(state):
        anomalies = [Mock(to_dict=Mock(return_value={"type": t, "severity": "medium"}))
                     for t in next(runs)]
        with patch.object(nodes, "_dict_to_invoice"), \
             patch.object(nodes, "InvoiceValidator") as validator:
            validator.return_value.validate_invoice.return_value = anomalies
            return nodes.validate_invoice_node(state)

    return validate


def test_retry_replaces_the_previous_attempts_anomalies():
    good = {"invoice_number": "INV-1"}
    with patch.object(nodes, "_calculate_risk_level", return_value="medium"):
        final, calls, _ = _run(
            [good] * 4, critic_error=None,
            validate=_validate_with([["math_error"], ["math_error"], ["math_error"], ["date_error"]]),
        )

    assert calls.count("validate") == 4
    assert [a["type"] for a in final["anomalies"]] == ["date_error"]


def test_failed_retry_clears_the_previous_attempts_anomalies():
    good = {"invoice_number": "INV-1"}
    with patch.object(nodes, "_calculate_risk_level", return_value="medium"):
        final, _, _ = _run([good, RuntimeError("groq down"), RuntimeError("groq down"),
                            RuntimeError("groq down")],
                           validate=_validate_with([["math_error"]]))

    assert final["status"] == "quarantined"
    assert final["anomalies"] == []
    assert final["risk_level"] == "unknown"


def test_validation_crash_clears_the_previous_attempts_anomalies():
    from langgraph.types import Overwrite

    with patch.object(nodes, "_dict_to_invoice", side_effect=KeyError("date")):
        update = nodes.validate_invoice_node(
            {"document_id": "d1", "extracted_data": {"invoice_number": "INV-1"},
             "anomalies": [{"type": "stale"}]}
        )

    assert isinstance(update["anomalies"], Overwrite)
    assert update["anomalies"].value == []
    assert update["risk_level"] == "unknown"
    assert update["compliance_anomalies"] == []
    assert update["compliance_audit_failed"] is False


def test_failed_extraction_clears_stale_compliance_results():
    with patch.object(nodes, "InvoiceExtractor") as extractor:
        extractor.return_value.structure_invoice.side_effect = RuntimeError("groq down")
        update = nodes.structure_invoice_node(
            {"document_id": "d1", "raw_text": "text", "retry_count": 1,
             "compliance_anomalies": [{"type": "billing_cap_exceeded"}],
             "compliance_audit_failed": True}
        )

    assert update["compliance_anomalies"] == []
    assert update["compliance_audit_failed"] is False
