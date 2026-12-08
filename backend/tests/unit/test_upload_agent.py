"""UploadAgent must only process files saved by the current request."""

from unittest.mock import Mock, patch

import pytest

from backend.agents.upload_agent import UploadAgent


@pytest.fixture
def agent():
    with patch.object(UploadAgent, "_initialize_tools"):
        a = UploadAgent()
    tool = Mock()
    tool.run.return_value = {"status": "success"}
    a.tools = {"InvoiceUploadTool": tool}
    return a, tool


def _plan(action):
    return {"steps": [{"tool": "InvoiceUploadTool", "action": action}]}


def test_known_file_id_resolves_to_saved_path(agent):
    a, tool = agent

    result = a.execute(
        _plan("process|file_id=file_1"),
        "q",
        user_id="user-a",
        uploaded_files={"file_1": "/srv/tmp/tmpabc.pdf"},
    )

    assert result["status"] == "success"
    kwargs = tool.run.call_args.kwargs
    assert kwargs["file_path"] == "/srv/tmp/tmpabc.pdf"
    assert kwargs["user_id"] == "user-a"


@pytest.mark.parametrize(
    "action",
    [
        "process|file_path=/etc/passwd",
        "process|file_path=C:\\Windows\\win.ini",
        "process|file_id=file_9",
        "process|file_id=/etc/passwd",
        "delete|file_id=file_1",
        "process",
    ],
)
def test_anything_but_a_known_id_is_refused(agent, action):
    a, tool = agent

    result = a.execute(
        _plan(action), "q", user_id="user-a", uploaded_files={"file_1": "/srv/tmp/x.pdf"}
    )

    assert result["status"] == "failure"
    tool.run.assert_not_called()


def test_no_uploaded_files_means_no_tool_runs(agent):
    a, tool = agent

    result = a.execute(
        _plan("process|file_id=file_1"), "q", user_id="user-a", uploaded_files={}
    )

    assert result["status"] == "failure"
    tool.run.assert_not_called()


def test_same_file_is_processed_only_once(agent):
    a, tool = agent
    a.tools["ContractUploadTool"] = tool
    plan = {"steps": [
        {"tool": "InvoiceUploadTool", "action": "process|file_id=file_1"},
        {"tool": "ContractUploadTool", "action": "process|file_id=file_1"},
    ]}

    result = a.execute(plan, "q", user_id="user-a", uploaded_files={"file_1": "/srv/tmp/x.pdf"})

    assert tool.run.call_count == 1
    assert [r["status"] for r in result["results"]] == ["success", "failed"]


@pytest.mark.parametrize("module, cls, extractor", [
    ("invoice_upload_tool", "InvoiceUploadTool",
     "backend.services.workflow_manager.get_shared_workflow_manager"),
    ("contract_upload_tool", "ContractUploadTool", "backend.ingestion.contract_extractor.ContractExtractor"),
    ("budget_upload_tool", "BudgetUploadTool", "backend.ingestion.budget_extractor.BudgetExtractor"),
])
def test_tools_never_delete_files(module, cls, extractor, tmp_path):
    import importlib

    tool_cls = getattr(importlib.import_module(f"backend.agents.tools.{module}"), cls)
    f = tmp_path / "doc.pdf"
    f.write_bytes(b"not really a pdf")

    with patch(extractor, side_effect=RuntimeError(f"cannot parse {f}")):
        result = tool_cls().run(
            action="process|file_id=file_1", user_id="user-a", file_path=str(f)
        )

    assert result["status"] == "failed"
    assert f.exists()
    assert str(tmp_path) not in result["error"]


def test_quarantined_upload_is_pending_review_not_success(agent):
    a, tool = agent
    tool.run.return_value = {"status": "quarantined", "document_id": "doc-1"}

    result = a.execute(
        _plan("process|file_id=file_1"),
        "q",
        user_id="user-a",
        uploaded_files={"file_1": "/srv/tmp/x.pdf"},
    )

    assert result["status"] == "pending_review"
    assert result["results"][0]["status"] == "quarantined"


@pytest.mark.parametrize("statuses, overall", [
    (["success", "success"], "success"),
    (["success", "quarantined"], "pending_review"),
    (["quarantined", "failed"], "partial"),
    (["failed", "failed"], "failure"),
])
def test_overall_status(agent, statuses, overall):
    a, tool = agent
    tool.run.side_effect = [{"status": s} for s in statuses]
    plan = {"steps": [
        {"tool": "InvoiceUploadTool", "action": f"process|file_id=file_{i}"}
        for i in range(len(statuses))
    ]}

    result = a.execute(
        plan, "q", user_id="user-a",
        uploaded_files={f"file_{i}": f"/srv/tmp/{i}.pdf" for i in range(len(statuses))},
    )

    assert result["status"] == overall
