"""GraphExplorerTool: owner required, labels whitelisted, real relationship names."""

from unittest.mock import Mock

import pytest

from backend.agents.tools.graph_explorer_tool import GraphExplorerTool


@pytest.fixture
def tool():
    t = GraphExplorerTool.__new__(GraphExplorerTool)
    t.neo4j_client = Mock(run_read_query=Mock(return_value=[]))
    return t


@pytest.mark.parametrize("user_id", ["", "   "])
def test_blank_owner_is_refused(tool, user_id):
    with pytest.raises(ValueError):
        tool.run(action='Find invoices for contractor "Acme"', user_id=user_id)


def test_owner_has_no_default():
    with pytest.raises(TypeError):
        GraphExplorerTool.run(Mock(), action="x")


def test_contractor_invoices_follow_issued(tool):
    tool.run(action='Find invoices for contractor "Acme"', user_id="user-a")

    cypher, params = tool.neo4j_client.run_read_query.call_args.args
    assert "[:ISSUED]" in cypher
    assert params["user_id"] == "user-a"


def test_unknown_label_never_reaches_neo4j(tool):
    result = tool._explore_generic(
        "x", "INV-001", "Invoice) DETACH DELETE n //", user_id="user-a"
    )

    assert result["status"] == "failed"
    tool.neo4j_client.run_read_query.assert_not_called()


def test_generic_exploration_filters_related_nodes_by_owner(tool):
    tool._explore_generic("x", "CONT-001", "Contractor", user_id="user-a")

    cypher, params = tool.neo4j_client.run_read_query.call_args.args
    assert "related.user_id = $user_id" in cypher
    assert "n.user_id IS NULL" not in cypher
    assert params["user_id"] == "user-a"
