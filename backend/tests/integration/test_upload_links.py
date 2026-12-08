"""Against a live Neo4j: an invoice that names its contract is linked to it."""

import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest

from backend.core.models import Contract, Invoice, LineItem
from backend.services.graph_builder import GraphBuilder


@pytest.fixture
def builder_and_ids():
    builder = GraphBuilder()
    tag = uuid.uuid4().hex[:8].upper()
    ids = {
        "contract": f"CONTRACT-LINK-{tag}",
        "contractor": f"Link Test Contractor {tag}",
        "project": f"PRJ-LINK-{tag}",
        "invoice": f"INV-2026-{tag[:4]}",
        "user": f"user-link-{tag}",
    }
    yield builder, ids
    builder.neo4j_client.run_query(
        """
        MATCH (n)
        WHERE n.user_id = $user OR n.name = $contractor OR n.id IN [$contractor, $project]
        DETACH DELETE n
        """,
        ids,
    )


def test_invoice_is_billed_against_its_contract(builder_and_ids):
    builder, ids = builder_and_ids
    builder.insert_contract(
        Contract(
            id=ids["contract"],
            contractor_id=ids["contractor"],
            project_id=ids["project"],
            value=Decimal("100000"),
            retention_rate=Decimal("0.1"),
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            terms="",
        ),
        user_id=ids["user"],
    )
    builder.insert_invoice(
        Invoice(
            invoice_number=ids["invoice"],
            date=date(2026, 3, 1),
            contractor_id=ids["contractor"],
            contract_id=ids["contract"],
            amount=Decimal("1000"),
            line_items=[LineItem(cost_code="01-100", description="Work", quantity=Decimal("1"),
                                 unit_price=Decimal("1000"), total=Decimal("1000"))],
            extracted_at=datetime.now(),
        ),
        user_id=ids["user"],
    )

    rows = builder.neo4j_client.run_query(
        """
        MATCH (i:Invoice {invoice_number: $invoice, user_id: $user})
              -[:BILLED_AGAINST]->(ct:Contract)
        RETURN ct.contract_id AS contract_id
        """,
        ids,
    )

    assert [r["contract_id"] for r in rows] == [ids["contract"]]
