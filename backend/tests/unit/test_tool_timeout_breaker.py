"""A tool that runs past the executor's deadline counts toward its breaker."""

import threading
import time
from unittest.mock import Mock

import pytest

from backend.agents import executor_agent
from backend.agents.executor_agent import ExecutorAgent


@pytest.fixture(autouse=True)
def no_real_tools(monkeypatch):
    """ExecutorAgent builds every registered tool on init; these tests pass their own."""
    monkeypatch.setattr(executor_agent, "TOOL_FACTORIES", {})


@pytest.fixture
def gate():
    """Blocks tool calls until set; set at teardown so abandoned threads exit."""
    event = threading.Event()
    yield event
    event.set()


def _wait_for_calls(tool, count):
    """Abandoned calls start in their own thread; wait until they have."""
    deadline = time.monotonic() + 5
    while tool.run.call_count < count and time.monotonic() < deadline:
        time.sleep(0.01)
    return tool.run.call_count


def _run(executor, tool):
    return executor._execute_tool_with_protection(
        "CypherQueryTool", tool, "q", "a", user_id="user-a"
    )


def _slow_tool(gate):
    return Mock(run=Mock(side_effect=lambda **_: gate.wait(5) and {"status": "success"}))


def test_repeated_timeouts_open_the_breaker(gate):
    executor = ExecutorAgent(tool_timeout=0.05, circuit_breaker_threshold=3)
    tool = _slow_tool(gate)

    statuses = [_run(executor, tool)["error_type"] for _ in range(3)]
    started = _wait_for_calls(tool, 3)
    fourth = _run(executor, tool)

    assert statuses == ["timeout"] * 3
    assert fourth["error_type"] == "circuit_open"
    assert started == 3
    assert tool.run.call_count == 3


def test_abandoned_call_finishing_late_does_not_reset_the_count():
    executor = ExecutorAgent(tool_timeout=0.05, circuit_breaker_threshold=3)
    first_gate, later_gate = threading.Event(), threading.Event()
    finished = threading.Event()

    def first_call(**_):
        first_gate.wait(5)
        finished.set()
        return {"status": "success"}

    tool = Mock(run=Mock(side_effect=first_call))
    try:
        assert _run(executor, tool)["error_type"] == "timeout"
        first_gate.set()
        assert finished.wait(5)

        tool.run.side_effect = lambda **_: later_gate.wait(5) and {"status": "success"}
        assert _run(executor, tool)["error_type"] == "timeout"
        assert _run(executor, tool)["error_type"] == "timeout"

        assert _run(executor, tool)["error_type"] == "circuit_open"
    finally:
        first_gate.set()
        later_gate.set()


def test_fast_success_resets_the_count(gate):
    executor = ExecutorAgent(tool_timeout=0.05, circuit_breaker_threshold=3)
    slow, fast = _slow_tool(gate), Mock(run=Mock(return_value={"status": "success"}))

    for tool in (slow, slow, fast, slow, slow):
        _run(executor, tool)

    assert _run(executor, slow)["error_type"] == "timeout"


def test_non_outage_error_is_not_counted():
    executor = ExecutorAgent(tool_timeout=1, circuit_breaker_threshold=2)
    tool = Mock(run=Mock(side_effect=ValueError("bad input")))

    results = [_run(executor, tool)["error_type"] for _ in range(4)]

    assert results == ["execution_error"] * 4


def test_tools_own_timeout_error_is_not_reported_as_the_deadline():
    executor = ExecutorAgent(tool_timeout=1, circuit_breaker_threshold=2)
    tool = Mock(run=Mock(side_effect=TimeoutError("query timed out")))

    results = [_run(executor, tool) for _ in range(3)]

    assert [r["error_type"] for r in results] == ["execution_error"] * 3
    assert "exceeded" not in results[0]["technical_error"]
