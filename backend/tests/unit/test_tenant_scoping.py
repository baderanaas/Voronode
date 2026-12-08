"""Owned graph nodes are keyed and read per user, never across tenants."""

from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from backend.core.models import Invoice
from backend.ingestion.compliance_auditor import ContractComplianceAuditor
from backend.services.graph_builder import GraphBuilder


@pytest.fixture
def builder():
    """GraphBuilder whose Neo4j client records every query."""
    with patch("backend.services.graph_builder.get_shared_neo4j_client") as client_cls:
        client = client_cls.return_value
        client.run_query.return_value = []
        yield GraphBuilder(), client


def _calls(client):
    return [(c.args[0], c.args[1]) for c in client.run_query.call_args_list]


@pytest.mark.parametrize(
    "method, arg, label",
    [
        ("get_invoice_by_id", "inv-1", "Invoice"),
        ("get_contract_by_id", "CT-1", "Contract"),
        ("get_budget_by_id", "BUD-1", "Budget"),
    ],
)
def test_lookups_match_on_owner(builder, method, arg, label):
    """Another user's node with the same id is never matched."""
    gb, client = builder
    getattr(gb, method)(arg, user_id="user-a")
    cypher, params = _calls(client)[-1]
    assert f"MATCH ({'i' if label == 'Invoice' else 'ct' if label == 'Contract' else 'b'}:{label} {{" in cypher
    assert "user_id: $user_id" in cypher
    assert params["user_id"] == "user-a"


def test_budgets_by_project_filters_owner(builder):
    """Projects are shared; only the caller's budgets and lines come back."""
    gb, client = builder
    gb.get_budgets_by_project("PRJ-1", user_id="user-a")
    cypher, params = _calls(client)[-1]
    assert "WHERE b.user_id = $user_id" in cypher
    assert "WHERE bl.user_id = $user_id" in cypher
    assert params == {"project_id": "PRJ-1", "user_id": "user-a"}


@pytest.mark.parametrize(
    "method", ["get_invoice_by_id", "get_contract_by_id", "get_budget_by_id", "get_budgets_by_project"]
)
def test_lookups_require_user_id(builder, method):
    """There is no default owner to fall back to."""
    gb, _ = builder
    with pytest.raises(TypeError):
        getattr(gb, method)("x")


def test_invoice_merge_is_keyed_by_owner(builder):
    """Re-using an invoice number under another user creates a separate node."""
    gb, client = builder
    client.run_query.return_value = [MagicMock()]
    invoice = Invoice(
        invoice_number="INV-1",
        date=date(2025, 1, 1),
        contractor_id="Acme",
        contract_id="CT-1",
        amount=Decimal("10"),
    )
    gb.insert_invoice(invoice, user_id="user-b")
    merges = [(c, p) for c, p in _calls(client) if "MERGE (i:Invoice" in c]
    assert merges
    cypher, params = merges[0]
    assert "MERGE (i:Invoice {invoice_number: $invoice_number, user_id: $user_id})" in cypher
    assert "Contract {contract_id: $contract_id, user_id: $user_id}" in cypher
    assert params["user_id"] == "user-b"


def test_auditor_reads_owner_contract_and_totals():
    """The contract and billed total both come from the invoice owner's data."""
    session = MagicMock()
    record = MagicMock()
    record.__getitem__.side_effect = lambda key: {"contract_id": "CT-1"} if key == "c" else None
    session.run.return_value.single.return_value = record
    neo4j = MagicMock()
    neo4j.driver.session.return_value.__enter__.return_value = session
    auditor = ContractComplianceAuditor(neo4j)

    auditor._get_contract_from_neo4j("CT-1", user_id="user-a")
    auditor._get_total_billed_for_contract("CT-1", user_id="user-a", exclude_invoice_number="INV-1")

    contract_call, total_call = session.run.call_args_list
    assert "user_id: $user_id" in contract_call.args[0]
    assert contract_call.kwargs["user_id"] == "user-a"
    assert "WHERE i.user_id = $user_id" in total_call.args[0]
    assert total_call.kwargs == {"contract_id": "CT-1", "user_id": "user-a", "exclude": "INV-1"}


def test_compliance_node_refuses_state_without_owner():
    """A document with no owner is not audited against anyone's contract."""
    from backend.ingestion.pipeline import nodes

    with patch.object(nodes.settings, "enable_compliance_audit", True):
        with pytest.raises(ValueError, match="user_id"):
            nodes.compliance_audit_node({"document_id": "d1", "extracted_data": {}})


@patch("backend.services.workflow_manager.WorkflowStore")
@patch("backend.services.workflow_manager.compile_workflow_with_checkpoints")
def test_resume_restores_owner_on_legacy_state(mock_compile, mock_store_cls):
    """State saved before user_id was stored gets its owner back on resume."""
    from backend.services.workflow_manager import WorkflowManager

    store = mock_store_cls.return_value
    store.get_workflow.return_value = {
        "user_id": "user-a",
        "state": {"document_id": "d1", "paused": True, "extracted_data": {"invoice_number": "INV-1"}},
    }
    workflow = mock_compile.return_value
    workflow.stream.return_value = []
    workflow.get_state.return_value = None

    WorkflowManager().resume_workflow("d1", {"approved": True}, user_id="user-a")

    seeded_state = workflow.update_state.call_args.args[1]
    assert seeded_state["user_id"] == "user-a"


@pytest.fixture
def workflow_tool():
    """WorkflowTool with a mocked WorkflowManager."""
    with patch("backend.agents.tools.workflow_tool.get_shared_workflow_manager") as get_manager:
        from backend.agents.tools.workflow_tool import WorkflowTool

        yield WorkflowTool(), get_manager.return_value


def test_workflow_tool_requires_user_id(workflow_tool):
    """The tool has no shared default owner."""
    tool, _ = workflow_tool
    with pytest.raises(TypeError):
        tool.run(action="list_quarantined")
    with pytest.raises(ValueError):
        tool.run(action="list_quarantined", user_id="")


def test_workflow_tool_scopes_every_action(workflow_tool):
    """List and status run as the calling user."""
    tool, manager = workflow_tool
    manager.get_quarantined_workflows.return_value = []
    manager.get_workflow_status.return_value = None

    tool.run(action="list_quarantined", user_id="user-a")
    manager.get_quarantined_workflows.assert_called_once_with(user_id="user-a")

    status = tool.run(action="get_status|workflow_id=d1", user_id="user-a")
    assert status["status"] == "failed"
    manager.get_workflow_status.assert_called_once_with("d1", user_id="user-a")


def test_workflow_tool_cannot_approve_quarantined_items(workflow_tool):
    """Only a person in the Quarantine Queue can approve; the agent cannot."""
    tool, manager = workflow_tool

    result = tool.run(action="resume|workflow_id=d1|approved=true", user_id="user-a")

    assert result["status"] == "failed"
    manager.resume_workflow.assert_not_called()


@patch("backend.services.workflow_manager.WorkflowStore")
@patch("backend.services.workflow_manager.compile_workflow_with_checkpoints")
def test_resume_refuses_other_owner(mock_compile, mock_store_cls):
    """A workflow owned by another user is never resumed."""
    from backend.services.workflow_manager import WorkflowManager

    mock_store_cls.return_value.get_workflow.return_value = {
        "user_id": "user-b",
        "state": {"document_id": "d1", "paused": True},
    }
    with pytest.raises(PermissionError):
        WorkflowManager().resume_workflow("d1", {"approved": True}, user_id="user-a")
    mock_compile.return_value.stream.assert_not_called()


def test_workflow_tool_is_registered_with_the_executor():
    """The planner prompt offers WorkflowTool, so the executor must be able to run it."""
    from backend.agents import executor_agent
    from backend.agents.tools.workflow_tool import WorkflowTool

    assert executor_agent.load_tool_class("WorkflowTool") is WorkflowTool


def test_workflow_tool_returns_json_ready_values(workflow_tool):
    """Postgres datetimes become ISO strings, and failures carry no exception text."""
    import json
    from datetime import datetime, timezone

    tool, manager = workflow_tool
    when = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    manager.get_quarantined_workflows.return_value = [
        {"document_id": "d1", "status": "quarantined", "created_at": when,
         "state": {"extracted_data": None}}
    ]
    manager.get_workflow_status.return_value = {
        "document_id": "d1", "user_id": "user-a", "status": "quarantined",
        "created_at": when, "updated_at": when, "state": {},
    }

    listed = tool.run(action="list_quarantined", user_id="user-a")
    status = tool.run(action="get_status|workflow_id=d1", user_id="user-a")
    json.dumps([listed, status])

    assert listed["workflows"][0]["created_at"] == when.isoformat()
    assert listed["workflows"][0]["extracted_data"] == {}
    assert status["workflow"]["updated_at"] == when.isoformat()

    manager.get_quarantined_workflows.side_effect = RuntimeError("postgres://secret-host")
    failed = tool.run(action="list_quarantined", user_id="user-a")
    assert "secret-host" not in failed["error"]
