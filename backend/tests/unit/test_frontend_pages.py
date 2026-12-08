"""Streamlit pages render, refresh and navigate without crashing (AppTest)."""

import importlib
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

FRONTEND = Path(__file__).resolve().parents[3] / "frontend"
sys.path.insert(0, str(FRONTEND))

APIClient = importlib.import_module("utils.api_client").APIClient

WORKFLOWS = [
    {"document_id": f"doc-{n}", "status": "quarantined", "risk_level": "high",
     "created_at": "2026-12-01T09:30:00Z"}
    for n in (1, 2)
]


def _details(workflow_id):
    return {
        "document_id": workflow_id,
        "status": "quarantined",
        "created_at": "2026-12-01T09:30:00Z",
        "state": {
            "extracted_data": {"invoice_number": "INV-1", "total_amount": 100},
            "anomalies": [{"type": "retention_violation", "severity": "high",
                           "message": "m"}],
            "pause_reason": "risk",
        },
    }


@pytest.fixture
def api():
    with patch.object(APIClient, "list_quarantined_workflows", return_value=WORKFLOWS), \
         patch.object(APIClient, "list_workflows", return_value=WORKFLOWS), \
         patch.object(APIClient, "get_workflow", side_effect=_details), \
         patch.object(APIClient, "get_graph_stats", return_value={}), \
         patch.object(APIClient, "list_conversations", return_value=[]):
        yield


def _app(page=None):
    at = AppTest.from_file(str(FRONTEND / "app.py"), default_timeout=10)
    at.session_state["token"] = "t"
    at.session_state["username"] = "alice"
    at.run()
    if page:
        at.switch_page(page)
        at.run()
    return at


def test_quarantine_queue_renders_every_workflow(api):
    at = _app("pages/Quarantine_Queue.py")

    assert not at.exception
    assert len(at.expander) == 2


@pytest.mark.parametrize("page, label", [
    ("pages/Quarantine_Queue.py", "Auto-refresh (10s)"),
    ("pages/Risk_Feed.py", "Auto-refresh (5s)"),
])
def test_auto_refresh_still_shows_the_page(api, page, label):
    at = _app(page)
    next(c for c in at.checkbox if c.label == label).check()
    at.run()

    assert not at.exception
    assert at.info or at.success


@pytest.mark.parametrize("label", [
    "Go to Quarantine Queue", "📤 Upload Invoice", "🔍 Explore Graph", "📊 View Analytics",
])
def test_risk_feed_navigation_buttons_work(api, label):
    at = _app("pages/Risk_Feed.py")
    next(b for b in at.sidebar.button if b.label == label).click()
    at.run()

    assert not at.exception
    assert not any(w.value == "Could not load alerts" for w in at.sidebar.warning)


def test_interrupted_chat_stream_is_not_sent_again(api):
    with patch.object(APIClient, "stream") as stream:
        at = _app()
        at.session_state["chat_messages"] = [{"role": "user", "content": "hi"}]
        at.session_state["stream_in_flight"] = True
        at.run()

    stream.assert_not_called()
    assert "interrupted" in at.session_state["chat_messages"][-1]["content"]
    assert any("interrupted" in m.value for m in at.markdown)


def test_logout_removes_every_session_key():
    from utils.session import logout

    state = {"token": "t", "username": "alice", "expand_doc-1": True,
             "reject_notes_doc-1": "private note", "stream_in_flight": True}

    logout(state)

    assert state["token"] is None
    assert not {"username", "expand_doc-1", "reject_notes_doc-1", "stream_in_flight"} & state.keys()
