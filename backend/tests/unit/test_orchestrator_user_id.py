"""The orchestrator must never fall back to a shared default user."""

from unittest.mock import Mock, patch

import pytest

from backend.agents import orchestrator
from backend.agents.orchestrator import _require_user_id


@pytest.mark.parametrize("state", [{}, {"user_id": None}, {"user_id": ""}])
def test_missing_user_id_raises(state):
    with pytest.raises(ValueError):
        _require_user_id(state)


def test_user_id_is_returned():
    assert _require_user_id({"user_id": "user-a"}) == "user-a"


def _state(**extra):
    return {
        "user_query": "q",
        "execution_mode": "one_way",
        "planner_output": {"plan": {"one_way": {"steps": []}}},
        **extra,
    }


def test_executor_node_refuses_state_without_user_id():
    with patch.object(orchestrator, "get_shared_executor"):
        with pytest.raises(ValueError):
            orchestrator.executor_node(_state())


def test_executor_node_passes_user_id_through():
    executor = Mock()
    executor.execute_one_way.return_value = {"results": []}
    with patch.object(orchestrator, "get_shared_executor", return_value=executor):
        orchestrator.executor_node(_state(user_id="user-a"))
    assert executor.execute_one_way.call_args.kwargs["user_id"] == "user-a"


def test_upload_agent_node_refuses_state_without_user_id():
    with patch.object(orchestrator, "UploadAgent"):
        with pytest.raises(ValueError):
            orchestrator.upload_agent_node(_state())


def test_upload_agent_node_passes_user_id_through():
    agent = Mock()
    agent.execute.return_value = {"results": []}
    with patch.object(orchestrator, "UploadAgent", return_value=agent):
        orchestrator.upload_agent_node(_state(user_id="user-a"))
    assert agent.execute.call_args.kwargs["user_id"] == "user-a"
