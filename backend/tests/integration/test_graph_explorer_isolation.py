"""GraphExplorerTool against a live Neo4j: a shared contractor never exposes
another user's invoices."""

import uuid

import pytest

from backend.agents.tools.graph_explorer_tool import GraphExplorerTool


@pytest.fixture
def seeded():
    tool = GraphExplorerTool()
    tag = uuid.uuid4().hex[:8]
    ids = {
        "contractor": f"CONT-T{tag}",
        "mine": f"INV-MINE-{tag}",
        "theirs": f"INV-THEIRS-{tag}",
        "item": f"LI-{tag}",
        "user_a": f"user-a-{tag}",
        "user_b": f"user-b-{tag}",
    }
    tool.neo4j_client.run_query(
        """
        CREATE (c:Contractor {id: $contractor, name: 'Isolation Test ' + $contractor})
        CREATE (c)-[:ISSUED]->(m:Invoice {id: $mine, invoice_number: $mine, user_id: $user_a})
        CREATE (c)-[:ISSUED]->(:Invoice {id: $theirs, invoice_number: $theirs, user_id: $user_b})
        CREATE (m)-[:CONTAINS_ITEM]->(:LineItem {id: $item})
        """,
        ids,
    )
    yield tool, ids
    tool.neo4j_client.run_query(
        """
        MATCH (n) WHERE n.id IN [$contractor, $mine, $theirs, $item]
        DETACH DELETE n
        """,
        ids,
    )


def _related_ids(result):
    return {r["related"]["id"] for r in result["relationships"] if r.get("related")}


def test_shared_contractor_shows_only_callers_invoices(seeded):
    tool, ids = seeded

    result = tool._explore_generic("x", ids["contractor"], "Contractor", user_id=ids["user_a"])

    assert result["status"] == "success"
    assert _related_ids(result) == {ids["mine"]}


def test_contractor_invoices_action_uses_issued(seeded):
    tool, ids = seeded

    result = tool.run(
        action=f'Find all invoices for contractor "{ids["contractor"]}"', user_id=ids["user_b"]
    )

    assert result["status"] == "success"
    assert [r["i"]["id"] for r in result["invoices"]] == [ids["theirs"]]


def test_line_item_follows_its_invoice_owner(seeded):
    tool, ids = seeded

    own = tool._explore_generic("x", ids["item"], "LineItem", user_id=ids["user_a"])
    other = tool._explore_generic("x", ids["item"], "LineItem", user_id=ids["user_b"])

    assert _related_ids(own) == {ids["mine"]}
    assert other["relationships"] == []


def test_another_users_invoice_is_not_a_start_node(seeded):
    tool, ids = seeded

    result = tool._explore_generic("x", ids["theirs"], "Invoice", user_id=ids["user_a"])

    assert result["relationships"] == []
