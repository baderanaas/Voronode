"""The executor and its tools are shared across requests; breakers count outages only."""

import inspect
from unittest.mock import Mock

import pytest

from backend.agents import executor_agent, orchestrator
from backend.core.circuit_breaker import CircuitBreaker, CircuitState


@pytest.fixture
def fresh_shared(monkeypatch):
    """A clean process-wide executor whose tools come from the given factories."""
    monkeypatch.setattr(executor_agent, "_shared_executor", None)

    def install(factories):
        monkeypatch.setattr(executor_agent, "TOOL_FACTORIES", factories)

    return install


def _state(user="user-a"):
    return {
        "user_query": "q",
        "user_id": user,
        "execution_mode": "one_way",
        "planner_output": {
            "plan": {"one_way": {"steps": [{"tool": "CypherQueryTool", "action": "a"}]}}
        },
    }


def _statuses(update):
    return [r["status"] for r in update["execution_results"]["results"]]


def test_executor_and_tools_built_once_across_requests(fresh_shared):
    factory = Mock(return_value=Mock(run=Mock(return_value={"status": "success"})))
    fresh_shared({"CypherQueryTool": factory})

    orchestrator.executor_node(_state("user-a"))
    orchestrator.executor_node(_state("user-b"))

    assert factory.call_count == 1
    assert executor_agent.get_shared_executor() is executor_agent.get_shared_executor()


def test_outage_failures_open_breaker_across_requests(fresh_shared):
    tool = Mock(run=Mock(side_effect=ConnectionRefusedError("neo4j down")))
    fresh_shared({"CypherQueryTool": Mock(return_value=tool)})

    for _ in range(3):
        orchestrator.executor_node(_state())
    update = orchestrator.executor_node(_state())

    results = update["execution_results"]["results"]
    assert results[0]["error_type"] == "circuit_open"
    assert tool.run.call_count == 3


def test_input_errors_never_open_breaker_for_other_users(fresh_shared):
    tool = Mock(run=Mock(side_effect=ValueError("bad input from user-a")))
    fresh_shared({"CypherQueryTool": Mock(return_value=tool)})

    for _ in range(10):
        orchestrator.executor_node(_state("user-a"))
    tool.run.side_effect = None
    tool.run.return_value = {"status": "success"}

    update = orchestrator.executor_node(_state("user-b"))

    assert _statuses(update) == ["success"]


def test_failed_tool_construction_is_retried(fresh_shared):
    tool = Mock(run=Mock(return_value={"status": "success"}))
    down = ValueError("Could not connect to a Chroma server")
    factory = Mock(side_effect=[down, down, tool])
    fresh_shared({"CypherQueryTool": factory})

    first = orchestrator.executor_node(_state())
    second = orchestrator.executor_node(_state())

    assert _statuses(first) == ["failed"]
    assert _statuses(second) == ["success"]
    assert factory.call_count == 3


def test_breaker_ignores_exceptions_it_does_not_count():
    breaker = CircuitBreaker(failure_threshold=1, timeout=60, expected_exception=ConnectionError)

    with pytest.raises(ValueError):
        breaker.call(Mock(side_effect=ValueError("input")))

    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0


def test_breaker_counts_only_consecutive_failures():
    breaker = CircuitBreaker(failure_threshold=3, timeout=60, expected_exception=ConnectionError)
    down = Mock(side_effect=ConnectionError("down"))

    for func in (down, down, Mock(return_value="ok"), down, down):
        try:
            breaker.call(func)
        except ConnectionError:
            pass

    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 2


@pytest.mark.parametrize("context", [None, {"previous": []}], ids=["one_way", "react"])
@pytest.mark.parametrize("tool_name", sorted(executor_agent.TOOL_MODULES))
def test_every_real_tool_accepts_executor_arguments(tool_name, context):
    """Every real tool class accepts exactly what the executor passes to run()."""
    cls = executor_agent.load_tool_class(tool_name)
    kwargs = executor_agent.tool_run_kwargs("q", "a", "u", context)

    inspect.signature(cls.run).bind(None, **kwargs)
