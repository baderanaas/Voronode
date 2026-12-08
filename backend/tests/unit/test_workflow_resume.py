"""Resuming a quarantined invoice continues from the review, not from the start."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from langgraph.checkpoint.memory import MemorySaver

from backend.ingestion.pipeline import invoice_workflow


def _fake_nodes(calls):
    def node(name, update):
        def run(state):
            calls.append(name)
            return update(state) if callable(update) else dict(update)

        return run

    return {
        "extract_text_node": node("extract_text", {"raw_text": "text"}),
        "structure_invoice_node": node(
            "structure_invoice", {"extracted_data": {"invoice_number": "INV-1", "bad": True}}
        ),
        "validate_invoice_node": node(
            "validate",
            lambda s: {
                "anomalies": [{"type": "validation"}],
                "risk_level": "medium" if s["extracted_data"].get("medium") else "low",
            },
        ),
        "compliance_audit_node": node(
            "compliance_audit",
            lambda s: {
                "anomalies": [{"type": "compliance"}],
                "risk_level": "critical" if s["extracted_data"].get("bad") else "low",
            },
        ),
        "critic_agent_node": node("critic", {}),
        "insert_graph_node": node("insert_graph", {"graph_updated": True}),
        "embed_vector_node": node("embed", {}),
        "finalize_node": node("finalize", {"status": "completed"}),
        "error_handler_node": node("error_handler", {"status": "failed"}),
        "check_for_critical_failure": lambda s: "continue",
        "should_retry_extraction": lambda s: "validate",
        "route_by_compliance_severity": lambda s: "quarantine"
        if s["extracted_data"].get("bad")
        else "clean",
        "should_continue_after_graph": lambda s: "embed",
    }


def _graph(calls):
    """The real workflow wiring with fake nodes and an in-memory checkpointer."""
    with patch.multiple(invoice_workflow, **_fake_nodes(calls)):
        return invoice_workflow.create_invoice_workflow_graph().compile(checkpointer=MemorySaver())


@pytest.fixture
def quarantined():
    """A WorkflowManager whose one invoice has run up to quarantine."""
    calls = []
    graph = _graph(calls)

    saved = {}
    store = MagicMock()
    store.save_workflow.side_effect = lambda doc_id, state, user_id: saved.update(
        {doc_id: {"user_id": user_id, "state": state}}
    )
    store.get_workflow.side_effect = lambda doc_id: saved.get(doc_id)

    with patch(
        "backend.services.workflow_manager.compile_workflow_with_checkpoints", return_value=graph
    ), patch("backend.services.workflow_manager.WorkflowStore", return_value=store):
        from backend.services.workflow_manager import WorkflowManager

        manager = WorkflowManager()
        state = manager.execute_sync(Path("invoice.pdf"), user_id="user-a")

    assert state["status"] == "quarantined"
    calls.clear()
    return manager, state["document_id"], calls


def test_approval_continues_after_quarantine(quarantined):
    manager, doc_id, calls = quarantined

    final = manager.resume_workflow(doc_id, {"approved": True}, user_id="user-a")

    assert calls == ["insert_graph", "embed", "finalize"]
    assert final["status"] == "completed"
    assert final["paused"] is False


def test_approval_does_not_duplicate_anomalies(quarantined):
    manager, doc_id, _ = quarantined

    final = manager.resume_workflow(doc_id, {"approved": True}, user_id="user-a")

    assert [a["type"] for a in final["anomalies"]] == ["validation", "compliance"]


def test_corrections_revalidate_corrected_data(quarantined):
    manager, doc_id, calls = quarantined

    final = manager.resume_workflow(
        doc_id, {"approved": False, "corrections": {"bad": False}}, user_id="user-a"
    )

    assert calls[:2] == ["validate", "compliance_audit"]
    assert "extract_text" not in calls
    assert final["extracted_data"]["bad"] is False
    assert final["status"] == "completed"


def test_corrections_that_fail_again_wait_for_new_review(quarantined):
    manager, doc_id, calls = quarantined

    final = manager.resume_workflow(
        doc_id, {"approved": False, "corrections": {"note": "x"}}, user_id="user-a"
    )

    assert "insert_graph" not in calls
    assert final["status"] == "quarantined"
    assert final["paused"] is True


def test_rejection_stops_without_inserting(quarantined):
    manager, doc_id, calls = quarantined

    final = manager.resume_workflow(doc_id, {"approved": False}, user_id="user-a")

    assert calls == []
    assert final["status"] == "rejected"
    assert final["paused"] is False


def test_approval_resumes_workflow_without_checkpoint(quarantined):
    """Workflows saved before checkpointing are seeded from the stored state."""
    manager, doc_id, calls = quarantined
    manager.workflow = _graph(calls)

    final = manager.resume_workflow(doc_id, {"approved": True}, user_id="user-a")

    assert calls == ["insert_graph", "embed", "finalize"]
    assert final["status"] == "completed"
    assert [a["type"] for a in final["anomalies"]] == ["validation", "compliance"]


def test_corrections_needing_more_work_are_not_re_extracted(quarantined):
    """Medium-risk corrected data goes back to a human, not the LLM critic loop."""
    manager, doc_id, calls = quarantined

    final = manager.resume_workflow(
        doc_id, {"approved": False, "corrections": {"bad": False, "medium": True}}, user_id="user-a"
    )

    assert calls == ["validate"]
    assert final["status"] == "quarantined"
    assert final["extracted_data"]["medium"] is True
    assert final["human_feedback"] is None


def test_failed_graph_insert_ends_failed_not_completed():
    calls = []
    fakes = _fake_nodes(calls)
    fakes["structure_invoice_node"] = lambda s: (
        calls.append("structure_invoice") or {"extracted_data": {"invoice_number": "INV-1"}}
    )
    fakes["insert_graph_node"] = lambda s: (
        calls.append("insert_graph") or {"graph_updated": False}
    )
    del fakes["should_continue_after_graph"]  # use the real routing

    with patch.multiple(invoice_workflow, **fakes):
        graph = invoice_workflow.create_invoice_workflow_graph().compile(
            checkpointer=MemorySaver()
        )
    final = graph.invoke(
        {"document_id": "doc-1", "user_id": "user-a"},
        {"configurable": {"thread_id": "doc-1"}},
    )

    assert calls[-2:] == ["insert_graph", "error_handler"]
    assert "finalize" not in calls
    assert final["status"] == "failed"


def test_failed_insert_after_approval_stays_quarantined_for_retry():
    calls = []
    inserts = iter([
        {"graph_updated": False, "graph_insert_failed": True},
        {"graph_updated": True, "graph_insert_failed": False, "neo4j_id": "neo-1"},
    ])
    fakes = _fake_nodes(calls)
    fakes["insert_graph_node"] = lambda s: calls.append("insert_graph") or next(inserts)
    del fakes["should_continue_after_graph"]  # use the real routing

    saved = {}
    store = MagicMock()
    store.save_workflow.side_effect = lambda doc_id, state, user_id: saved.update(
        {doc_id: {"user_id": user_id, "state": state}}
    )
    store.get_workflow.side_effect = lambda doc_id: saved.get(doc_id)

    with patch.multiple(invoice_workflow, **fakes):
        graph = invoice_workflow.create_invoice_workflow_graph().compile(
            checkpointer=MemorySaver()
        )
    with patch(
        "backend.services.workflow_manager.compile_workflow_with_checkpoints", return_value=graph
    ), patch("backend.services.workflow_manager.WorkflowStore", return_value=store):
        from backend.services.workflow_manager import WorkflowManager

        manager = WorkflowManager()
        doc_id = manager.execute_sync(Path("invoice.pdf"), user_id="user-a")["document_id"]

        failed = manager.resume_workflow(doc_id, {"approved": True}, user_id="user-a")
        assert failed["status"] == "quarantined"
        assert failed["paused"] is True
        assert "approve again" in failed["pause_reason"]
        assert "error_handler" not in calls

        retried = manager.resume_workflow(doc_id, {"approved": True}, user_id="user-a")

    assert retried["status"] == "completed"
    assert retried["neo4j_id"] == "neo-1"


def test_failed_insert_after_corrections_stays_quarantined():
    calls = []
    fakes = _fake_nodes(calls)
    fakes["insert_graph_node"] = lambda s: (
        calls.append("insert_graph") or {"graph_updated": False, "graph_insert_failed": True}
    )
    del fakes["should_continue_after_graph"]  # use the real routing

    saved = {}
    store = MagicMock()
    store.save_workflow.side_effect = lambda doc_id, state, user_id: saved.update(
        {doc_id: {"user_id": user_id, "state": state}}
    )
    store.get_workflow.side_effect = lambda doc_id: saved.get(doc_id)

    with patch.multiple(invoice_workflow, **fakes):
        graph = invoice_workflow.create_invoice_workflow_graph().compile(
            checkpointer=MemorySaver()
        )
    with patch(
        "backend.services.workflow_manager.compile_workflow_with_checkpoints", return_value=graph
    ), patch("backend.services.workflow_manager.WorkflowStore", return_value=store):
        from backend.services.workflow_manager import WorkflowManager

        manager = WorkflowManager()
        doc_id = manager.execute_sync(Path("invoice.pdf"), user_id="user-a")["document_id"]

        corrected = manager.resume_workflow(
            doc_id, {"approved": False, "corrections": {"bad": False}}, user_id="user-a"
        )
        assert "insert_graph" in calls
        assert "error_handler" not in calls
        assert corrected["status"] == "quarantined"
        assert corrected["paused"] is True
        assert "Storing the reviewed invoice failed" in corrected["pause_reason"]

        # A later correction that fails validation must report that, not the old insert failure.
        again = manager.resume_workflow(
            doc_id, {"approved": False, "corrections": {"bad": True}}, user_id="user-a"
        )

    assert again["status"] == "quarantined"
    assert "Storing" not in again["pause_reason"]


@pytest.mark.parametrize("insert, updated, failed", [
    (RuntimeError("neo4j down"), False, True),
    ("neo-1", True, False),
])
def test_insert_graph_node_records_whether_the_insert_failed(insert, updated, failed):
    from backend.ingestion.pipeline import nodes

    builder = MagicMock()
    if isinstance(insert, Exception):
        builder.insert_invoice.side_effect = insert
    else:
        builder.insert_invoice.return_value = insert
    state = {"document_id": "doc-1", "user_id": "user-a", "extracted_data": {}}

    with patch.object(nodes, "_dict_to_invoice", return_value=MagicMock()), \
         patch.object(nodes, "GraphBuilder", return_value=builder):
        update = nodes.insert_graph_node(state)

    assert update["graph_updated"] is updated
    assert update["graph_insert_failed"] is failed
