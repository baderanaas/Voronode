"""Dependency outages reach the shared circuit breaker; input errors do not."""

from unittest.mock import Mock, patch

import anthropic
import groq
import httpx
import openai
import pytest
import requests
from neo4j import GraphDatabase
from urllib3.exceptions import ProtocolError

from backend.agents import executor_agent, orchestrator
from backend.agents.tools.compliance_check_tool import ComplianceCheckTool
from backend.agents.tools.cypher_query_tool import CypherQueryTool
from backend.agents.tools.graph_explorer_tool import GraphExplorerTool
from backend.agents.tools.vector_search_tool import VectorSearchTool
from backend.agents.tools.web_search_tool import WebSearchTool
from backend.core.outages import OUTAGE_ERRORS, DependencyUnavailable, is_outage
from backend.graph.client import Neo4jClient
from backend.services.llm_client import AnthropicClient, GroqClient, OpenAIClient
from backend.vector.client import ChromaDBClient

CLOSED_PORT = 7999


def _bare(cls, **attrs):
    tool = cls.__new__(cls)
    for name, value in attrs.items():
        setattr(tool, name, value)
    return tool


def _unreachable_neo4j():
    client = Neo4jClient.__new__(Neo4jClient)
    client.driver = GraphDatabase.driver(
        f"bolt://127.0.0.1:{CLOSED_PORT}", auth=("neo4j", "unused"), connection_timeout=2
    )
    return client


def _anthropic_down():
    return anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))


def _cypher_tool(llm_error=None):
    llm = Mock()
    if llm_error:
        llm.extract_json.side_effect = llm_error
    else:
        llm.extract_json.return_value = {"template": "find_invoices", "params": {}}
    return _bare(CypherQueryTool, llm=llm, neo4j_client=_unreachable_neo4j())


TOOLS_DOWN = {
    "cypher_llm": lambda: _cypher_tool(llm_error=_anthropic_down()),
    "cypher_neo4j": lambda: _cypher_tool(),
    "graph_explorer": lambda: _bare(GraphExplorerTool, neo4j_client=_unreachable_neo4j()),
    "compliance": lambda: _bare(ComplianceCheckTool, neo4j_client=_unreachable_neo4j()),
    "vector": lambda: _bare(
        VectorSearchTool,
        chroma_client=Mock(search=Mock(side_effect=httpx.ConnectError("refused"))),
    ),
    "web": lambda: _bare(
        WebSearchTool, client=Mock(search=Mock(side_effect=requests.ConnectionError("down")))
    ),
}

ACTIONS = {
    "cypher_llm": "Total of all invoices",
    "cypher_neo4j": "Total of all invoices",
    "graph_explorer": 'Find invoices for contractor "Acme"',
    "compliance": "Check compliance of invoice INV-2024-0001",
    "vector": "Find invoices about concrete",
    "web": "Search the web for concrete prices",
}


@pytest.mark.parametrize("name", sorted(TOOLS_DOWN))
def test_tool_lets_outages_reach_the_breaker(name):
    tool = TOOLS_DOWN[name]()

    with pytest.raises(OUTAGE_ERRORS):
        tool.run(query="q", action=ACTIONS[name], user_id="user-a")


CLOSED_URL = f"http://127.0.0.1:{CLOSED_PORT}"

REAL_LLM_CLIENTS_DOWN = {
    "anthropic": (AnthropicClient, lambda: anthropic.Anthropic(api_key="x", base_url=CLOSED_URL, max_retries=0)),
    "openai": (OpenAIClient, lambda: openai.OpenAI(api_key="x", base_url=CLOSED_URL, max_retries=0)),
    "groq": (GroqClient, lambda: groq.Groq(api_key="x", base_url=CLOSED_URL, max_retries=0)),
}


@pytest.mark.parametrize("name", sorted(REAL_LLM_CLIENTS_DOWN))
def test_unreachable_llm_api_is_an_outage(name):
    """The project's LLM wrapper, with the real SDK, against a closed port."""
    wrapper_cls, sdk = REAL_LLM_CLIENTS_DOWN[name]
    wrapper = wrapper_cls()
    wrapper.client = sdk()

    with pytest.raises(OUTAGE_ERRORS) as raised:
        wrapper.extract_json("Return {}")

    assert is_outage(raised.value)


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("refused"),
        httpx.ConnectTimeout("no answer"),
        requests.ConnectTimeout("no answer"),
        ConnectionRefusedError("refused"),
        DependencyUnavailable("Could not connect"),
    ],
    ids=lambda e: type(e).__name__,
)
def test_connect_failures_open_the_breaker(shared, error):
    tool = Mock(run=Mock(side_effect=error))
    shared(Mock(return_value=tool))

    for _ in range(4):
        result = _first_result(orchestrator.executor_node(_state()))

    assert result["error_type"] == "circuit_open"
    assert tool.run.call_count == 3


def test_cypher_tool_lets_real_anthropic_outage_through():
    llm = AnthropicClient()
    llm.client = REAL_LLM_CLIENTS_DOWN["anthropic"][1]()
    tool = _bare(CypherQueryTool, llm=llm, neo4j_client=_unreachable_neo4j())

    with pytest.raises(OUTAGE_ERRORS):
        tool.run(query="q", action="Total of all invoices", user_id="user-a")


def test_tool_still_reports_input_errors_as_failed():
    tool = _cypher_tool(llm_error=ValueError("not valid JSON"))

    result = tool.run(query="q", action="nonsense", user_id="user-a")

    assert result["status"] == "failed"


def test_unreachable_chroma_server_is_an_outage():
    with patch("backend.vector.client.settings") as fake:
        fake.chromadb_host, fake.chromadb_port = "127.0.0.1", CLOSED_PORT
        with pytest.raises(DependencyUnavailable):
            ChromaDBClient()


@pytest.fixture
def shared(monkeypatch):
    monkeypatch.setattr(executor_agent, "_shared_executor", None)

    def install(factory):
        monkeypatch.setattr(executor_agent, "TOOL_FACTORIES", {"GraphExplorerTool": factory})

    return install


def _state():
    return {
        "user_query": "q",
        "user_id": "user-a",
        "execution_mode": "one_way",
        "planner_output": {
            "plan": {
                "one_way": {
                    "steps": [
                        {"tool": "GraphExplorerTool", "action": 'Find invoices for contractor "Acme"'}
                    ]
                }
            }
        },
    }


def _first_result(update):
    return update["execution_results"]["results"][0]


def test_neo4j_outage_opens_the_breaker(shared):
    tool = _bare(GraphExplorerTool, neo4j_client=_unreachable_neo4j())
    shared(Mock(return_value=tool))

    for _ in range(3):
        assert _first_result(orchestrator.executor_node(_state()))["status"] == "failed"

    with patch.object(tool, "run", wraps=tool.run) as run:
        result = _first_result(orchestrator.executor_node(_state()))

    assert result["error_type"] == "circuit_open"
    run.assert_not_called()


def _slow_request_errors():
    request = httpx.Request("POST", "https://api.anthropic.com")
    response = httpx.Response(500, request=request)
    return {
        "llm_read_timeout": anthropic.APITimeoutError(request=request),
        "llm_5xx": anthropic.InternalServerError("boom", response=response, body=None),
        "http_read_timeout": httpx.ReadTimeout("slow", request=request),
        "requests_read_timeout": requests.ReadTimeout("slow"),
        "socket_timeout": TimeoutError("slow"),
        "llm_dropped_mid_response": _sdk_error_caused_by(httpx.RemoteProtocolError("closed")),
        "requests_aborted": requests.ConnectionError(ProtocolError("Connection aborted.")),
        "connection_reset": ConnectionResetError("reset by peer"),
    }


def _sdk_error_caused_by(cause):
    request = httpx.Request("POST", "https://api.anthropic.com")
    try:
        try:
            raise cause
        except Exception as err:
            raise anthropic.APIConnectionError(request=request) from err
    except anthropic.APIConnectionError as wrapped:
        return wrapped


@pytest.mark.parametrize("name", sorted(_slow_request_errors()))
def test_errors_a_request_can_cause_never_open_the_breaker(shared, name):
    error = _slow_request_errors()[name]
    tool = Mock(run=Mock(side_effect=error))
    shared(Mock(return_value=tool))

    for _ in range(5):
        orchestrator.executor_node(_state())

    assert tool.run.call_count == 5


def test_outage_while_building_opens_the_breaker(shared):
    factory = Mock(side_effect=DependencyUnavailable("Could not connect to a Chroma server"))
    shared(factory)

    for _ in range(5):
        result = _first_result(orchestrator.executor_node(_state()))

    assert result["status"] == "failed"
    assert "temporarily unavailable" in result["error"]
    assert factory.call_count == 3
