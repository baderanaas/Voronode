"""Chat contract and budget uploads with validation warnings are held for review."""

import json
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.agents.tools.budget_upload_tool import BudgetUploadTool
from backend.agents.tools.contract_upload_tool import ContractUploadTool
from backend.api.routers import workflows
from backend.auth.dependencies import get_current_user
from backend.core.models import Budget, BudgetLine, Contract
from backend.services import document_review

STORE = "backend.storage.workflow_store.WorkflowStore"
GRAPH = "backend.services.graph_builder.GraphBuilder"


def _contract():
    return Contract(
        id="CON-1",
        contractor_id="CTR-1",
        contractor_name="Acme",
        project_id="PRJ-1",
        value=Decimal("50000.00"),
        retention_rate=Decimal("0.25"),
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        terms="Net 30",
        unit_price_schedule={"03-300": Decimal("125.50")},
        extracted_at=datetime(2026, 12, 1, 9, 30),
    )


def _budget_data(warnings):
    return {
        "project_id": "PRJ-1",
        "project_name": "Tower",
        "budget_lines": [{
            "id": "PRJ-1-BUD-001", "project_id": "PRJ-1", "cost_code": "03-300",
            "description": "Concrete", "allocated": Decimal("1000.10"),
            "spent": Decimal("200"), "remaining": Decimal("800.10"),
        }],
        "metadata": {
            "total_allocated": Decimal("1000.10"),
            "total_spent": Decimal("200"),
            "line_count": 1,
            "extracted_at": "2026-12-01T09:30:00",
            "validation_warnings": warnings,
        },
    }


@pytest.fixture
def saved():
    """Patch WorkflowStore; saved rows go through real json.dumps, as in Postgres."""
    rows = {}
    store = Mock()

    def save(doc_id, state, user_id):
        rows[doc_id] = {"user_id": user_id, "state": json.loads(json.dumps(state))}

    store.save_workflow.side_effect = save
    with patch(STORE, return_value=store):
        yield rows


def test_clean_warnings_drops_blanks_and_prompt_placeholders():
    assert document_review.clean_warnings(
        ["<list of warnings if any>", "", "  ", None, "Duplicate cost code 03-300"]
    ) == ["Duplicate cost code 03-300"]
    assert document_review.clean_warnings("Only one") == ["Only one"]
    assert document_review.clean_warnings(None) == []


def test_contract_with_warnings_is_quarantined_not_stored(saved, tmp_path):
    extractor = Mock()
    extractor.validate_extracted_contract.return_value = ["Retention rate 25% is unusually high (>20%)"]
    extractor._build_contract_model.return_value = _contract()

    with patch("backend.ingestion.contract_extractor.ContractExtractor", return_value=extractor), \
         patch(GRAPH) as graph:
        result = ContractUploadTool().run(user_id="user-a", file_path=str(tmp_path / "c.pdf"))

    graph.assert_not_called()
    assert result["status"] == "quarantined"
    assert result["requires_review"] is True
    assert result["contract_id"] == "CON-1"
    assert "not been stored" in result["summary"]
    row = saved[result["document_id"]]
    assert row["user_id"] == "user-a"
    assert row["state"]["document_type"] == "contract"
    assert row["state"]["paused"] is True
    assert row["state"]["anomalies"] == [{
        "type": "contract_validation", "severity": "medium",
        "message": "Retention rate 25% is unusually high (>20%)",
    }]


def test_contract_without_warnings_is_stored(saved, tmp_path):
    extractor = Mock()
    extractor.validate_extracted_contract.return_value = []
    extractor._build_contract_model.return_value = _contract()

    with patch("backend.ingestion.contract_extractor.ContractExtractor", return_value=extractor), \
         patch(GRAPH) as graph:
        graph.return_value.insert_contract.return_value = "CON-1"
        result = ContractUploadTool().run(user_id="user-a", file_path=str(tmp_path / "c.pdf"))

    assert result["status"] == "success"
    assert graph.return_value.insert_contract.call_args.kwargs["user_id"] == "user-a"
    assert saved == {}


def test_budget_with_warnings_is_quarantined_not_stored(saved, tmp_path):
    extractor = Mock()
    extractor.extract_and_validate.return_value = _budget_data(["Duplicate cost code 03-300"])

    with patch("backend.ingestion.budget_extractor.BudgetExtractor", return_value=extractor), \
         patch(GRAPH) as graph:
        result = BudgetUploadTool().run(user_id="user-a", file_path=str(tmp_path / "b.xlsx"))

    graph.assert_not_called()
    assert result["status"] == "quarantined"
    assert result["warnings"] == ["Duplicate cost code 03-300"]
    state = saved[result["document_id"]]["state"]
    assert state["document_type"] == "budget"
    assert state["extracted_data"]["budget_lines"][0]["cost_code"] == "03-300"


def test_budget_with_only_a_placeholder_warning_is_stored(saved, tmp_path):
    extractor = Mock()
    extractor.extract_and_validate.return_value = _budget_data(["<list of warnings if any>"])

    with patch("backend.ingestion.budget_extractor.BudgetExtractor", return_value=extractor), \
         patch(GRAPH) as graph:
        graph.return_value.insert_budget.return_value = "PRJ-1-BUD-001"
        result = BudgetUploadTool().run(user_id="user-a", file_path=str(tmp_path / "b.xlsx"))

    assert result["status"] == "success"
    assert saved == {}


def test_stored_payloads_rebuild_the_same_models():
    contract = _contract()
    lines = [BudgetLine(**line) for line in _budget_data([])["budget_lines"]]
    budget = Budget(
        id="PRJ-1-BUD-001", project_id="PRJ-1", total_allocated=Decimal("1000.10"),
        total_remaining=Decimal("800.10"), line_count=1,
    )

    with patch(GRAPH) as graph:
        document_review.store_document(
            "contract",
            json.loads(json.dumps({"contract": contract.model_dump(mode="json")})),
            user_id="user-a",
        )
        document_review.store_document(
            "budget",
            json.loads(json.dumps({
                "budget": budget.model_dump(mode="json"),
                "budget_lines": [line.model_dump(mode="json") for line in lines],
            })),
            user_id="user-a",
        )

    assert graph.return_value.insert_contract.call_args.args[0] == contract
    args = graph.return_value.insert_budget.call_args.args
    assert args[0] == budget
    assert args[1] == lines


def _quarantined_contract():
    # Needs the `saved` fixture active so WorkflowStore is patched.
    state = document_review.quarantine_document(
        "contract", {"contract": _contract().model_dump(mode="json")}, ["w"], user_id="user-a"
    )
    return json.loads(json.dumps(state))


@pytest.fixture
def manager(saved):
    """A WorkflowManager whose store is the saved rows; the invoice graph must not run."""
    store = Mock()
    store.get_workflow.side_effect = lambda doc_id: saved.get(doc_id)
    store.save_workflow.side_effect = lambda doc_id, state, user_id: saved.update(
        {doc_id: {"user_id": user_id, "state": state}}
    )
    graph = MagicMock()
    with patch(
        "backend.services.workflow_manager.compile_workflow_with_checkpoints", return_value=graph
    ), patch("backend.services.workflow_manager.WorkflowStore", return_value=store):
        from backend.services.workflow_manager import WorkflowManager

        yield WorkflowManager(), graph


def test_approving_a_contract_stores_it_for_the_owner(saved, manager):
    wm, graph = manager
    doc_id = _quarantined_contract()["document_id"]

    with patch(GRAPH) as builder:
        builder.return_value.insert_contract.return_value = "CON-1"
        final = wm.resume_workflow(doc_id, {"approved": True}, user_id="user-a")

    assert builder.return_value.insert_contract.call_args.kwargs["user_id"] == "user-a"
    assert final["status"] == "completed"
    assert final["neo4j_id"] == "CON-1"
    assert saved[doc_id]["state"]["paused"] is False
    graph.stream.assert_not_called()
    with pytest.raises(ValueError):
        wm.resume_workflow(doc_id, {"approved": True}, user_id="user-a")


def test_failed_store_on_approval_stays_in_the_queue_for_retry(saved, manager):
    wm, _ = manager
    doc_id = _quarantined_contract()["document_id"]

    with patch(GRAPH) as builder:
        builder.return_value.insert_contract.side_effect = RuntimeError("neo4j down")
        final = wm.resume_workflow(doc_id, {"approved": True}, user_id="user-a")

    assert final["status"] == "quarantined"
    assert saved[doc_id]["state"]["paused"] is True
    assert "approve again" in saved[doc_id]["state"]["pause_reason"]

    with patch(GRAPH) as builder:
        builder.return_value.insert_contract.return_value = "CON-1"
        retried = wm.resume_workflow(doc_id, {"approved": True}, user_id="user-a")

    assert retried["status"] == "completed"


def test_approval_with_corrections_is_refused(saved, manager):
    wm, _ = manager
    doc_id = _quarantined_contract()["document_id"]

    with patch(GRAPH) as builder, pytest.raises(document_review.CorrectionsNotSupported):
        wm.resume_workflow(doc_id, {"approved": True, "corrections": {"value": 1}}, user_id="user-a")

    builder.assert_not_called()
    assert saved[doc_id]["state"]["paused"] is True


def test_rejecting_a_contract_stores_nothing(saved, manager):
    wm, _ = manager
    doc_id = _quarantined_contract()["document_id"]

    with patch(GRAPH) as builder:
        final = wm.resume_workflow(doc_id, {"approved": False}, user_id="user-a")

    builder.assert_not_called()
    assert final["status"] == "rejected"


def test_another_user_cannot_resume_a_contract(saved, manager):
    wm, _ = manager
    doc_id = _quarantined_contract()["document_id"]

    with pytest.raises(PermissionError):
        wm.resume_workflow(doc_id, {"approved": True}, user_id="user-b")


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(workflows.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": "user-a", "username": "alice"}
    return TestClient(app)


def test_quarantine_list_includes_contract_rows(client, saved):
    state = _quarantined_contract()
    wm = Mock()
    wm.get_quarantined_workflows.return_value = [{
        "document_id": state["document_id"], "status": "quarantined", "risk_level": "medium",
        "retry_count": 0, "state": state,
        "created_at": "2026-12-01T09:30:00Z", "updated_at": "2026-12-01T09:30:00Z",
    }]

    with patch.object(workflows, "get_workflow_manager", return_value=wm):
        response = client.get("/api/workflows/quarantined")

    assert response.status_code == 200
    body = response.json()
    assert body[0]["document_type"] == "contract"
    assert body[0]["anomalies"][0]["message"] == "w"


def test_corrections_for_a_contract_are_refused_with_409(client, saved, manager):
    wm, _ = manager
    doc_id = _quarantined_contract()["document_id"]

    with patch.object(workflows, "get_workflow_manager", return_value=wm):
        response = client.post(
            f"/api/workflows/{doc_id}/resume",
            json={"approved": False, "corrections": {"value": 1}},
        )

    assert response.status_code == 409
    assert saved[doc_id]["state"]["paused"] is True


def test_resume_response_reports_the_stored_contract(client, saved, manager):
    wm, _ = manager
    doc_id = _quarantined_contract()["document_id"]

    with patch.object(workflows, "get_workflow_manager", return_value=wm), patch(GRAPH) as builder:
        builder.return_value.insert_contract.return_value = "CON-1"
        response = client.post(f"/api/workflows/{doc_id}/resume", json={"approved": True})

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["document_type"] == "contract"
    assert body["stored_id"] == "CON-1"
    assert body["invoice_id"] is None


def test_quarantine_page_shows_contract_without_correct_tab():
    from backend.tests.unit import test_frontend_pages as pages

    contract_row = {"document_id": "doc-c", "document_type": "contract",
                    "status": "quarantined", "risk_level": "medium",
                    "created_at": "2026-12-01T09:30:00Z"}
    details = {"document_id": "doc-c", "status": "quarantined",
               "created_at": "2026-12-01T09:30:00Z",
               "state": {"document_type": "contract",
                         "extracted_data": {"contract": {"id": "CON-1"}},
                         "anomalies": [{"type": "contract_validation", "severity": "medium",
                                        "message": "w"}],
                         "pause_reason": "1 validation warning(s) need review"}}
    with patch.object(pages.APIClient, "list_quarantined_workflows", return_value=[contract_row]), \
         patch.object(pages.APIClient, "list_workflows", return_value=[contract_row]), \
         patch.object(pages.APIClient, "get_workflow", return_value=details), \
         patch.object(pages.APIClient, "get_graph_stats", return_value={}), \
         patch.object(pages.APIClient, "list_conversations", return_value=[]):
        at = pages._app("pages/Quarantine_Queue.py")

    assert not at.exception
    assert [t.label for t in at.tabs] == ["✅ Approve", "❌ Reject"]
    assert any(b.label == "✅ Approve Contract" for b in at.button)


def test_unknown_type_is_refused(saved):
    with pytest.raises(ValueError):
        document_review.quarantine_document("invoice", {}, ["w"], user_id="user-a")
    with pytest.raises(ValueError):
        document_review.store_document("invoice", {}, user_id="user-a")
