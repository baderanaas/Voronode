from typing import Dict, List, Tuple, Union
from dataclasses import dataclass


@dataclass
class NodeDefinition:
    """
    A node label and its schema.

    unique_constraints entries are a property name, or a tuple of names for a
    composite constraint. Owned labels use (key, "user_id") so two users can hold
    the same business key (invoice number, contract id, ...) as separate nodes.
    """

    label: str
    properties: List[str]
    unique_constraints: List[Union[str, Tuple[str, ...]]]
    indexes: List[str]


@dataclass
class RelationshipDefinition:
    from_node: str
    rel_type: str
    to_node: str
    properties: List[str]


# Node Definitions
NODES: List[NodeDefinition] = [
    NodeDefinition(
        label="Project",
        properties=["id", "name", "budget", "start_date", "end_date", "status"],
        unique_constraints=["id"],
        indexes=["name", "status"]
    ),
    NodeDefinition(
        label="Contractor",
        properties=["id", "name", "license_number", "rating"],
        unique_constraints=["id", "license_number"],
        indexes=["name"]
    ),
    NodeDefinition(
        label="Contract",
        properties=["id", "contract_id", "user_id", "value", "retention_rate", "start_date", "end_date", "terms"],
        unique_constraints=[("id", "user_id"), ("contract_id", "user_id")],
        indexes=["start_date"]
    ),
    NodeDefinition(
        label="Invoice",
        properties=["id", "invoice_number", "user_id", "date", "amount", "status", "due_date"],
        unique_constraints=["id", ("invoice_number", "user_id")],
        indexes=["date", "status"]
    ),
    NodeDefinition(
        label="LineItem",
        properties=["id", "description", "quantity", "unit_price", "total", "cost_code"],
        unique_constraints=["id"],
        indexes=["cost_code"]
    ),
    NodeDefinition(
        label="BudgetLine",
        properties=["id", "user_id", "cost_code", "description", "allocated", "spent", "remaining"],
        unique_constraints=[("id", "user_id")],
        indexes=["cost_code"]
    ),
    NodeDefinition(
        label="Budget",
        properties=["id", "budget_id", "user_id", "project_id", "total_allocated", "total_spent", "total_remaining"],
        unique_constraints=[("id", "user_id")],
        indexes=["project_id"]
    ),
    NodeDefinition(
        label="RiskFactor",
        properties=["id", "type", "severity", "description", "detected_date", "status"],
        unique_constraints=["id"],
        indexes=["severity", "status"]
    ),
]

# Relationship Definitions
RELATIONSHIPS: List[RelationshipDefinition] = [
    RelationshipDefinition("Project", "HAS_BUDGET", "BudgetLine", []),
    RelationshipDefinition("Contractor", "HAS_CONTRACT", "Contract", ["signed_date"]),
    RelationshipDefinition("Contract", "BELONGS_TO", "Project", []),
    RelationshipDefinition("Invoice", "BILLED_AGAINST", "Contract", []),
    RelationshipDefinition("Invoice", "CONTAINS_ITEM", "LineItem", ["line_number"]),
    RelationshipDefinition("LineItem", "MAPS_TO", "BudgetLine", ["variance"]),
    RelationshipDefinition("Invoice", "HAS_RISK", "RiskFactor", ["confidence_score"]),
    RelationshipDefinition("Project", "HAS_RISK", "RiskFactor", []),
]


def generate_schema_cypher() -> str:
    """Generate Cypher script to create schema"""
    queries = []

    # Create constraints (also creates indexes automatically)
    for node in NODES:
        for constraint in node.unique_constraints:
            props = (constraint,) if isinstance(constraint, str) else constraint
            name = f"{node.label}_{'_'.join(props)}_unique"
            target = (
                f"n.{props[0]}"
                if len(props) == 1
                else "(" + ", ".join(f"n.{prop}" for prop in props) + ")"
            )
            queries.append(
                f"CREATE CONSTRAINT {name} IF NOT EXISTS "
                f"FOR (n:{node.label}) REQUIRE {target} IS UNIQUE;"
            )

    # Create additional indexes
    for node in NODES:
        for index_prop in node.indexes:
            queries.append(
                f"CREATE INDEX {node.label}_{index_prop}_idx IF NOT EXISTS "
                f"FOR (n:{node.label}) ON (n.{index_prop});"
            )

    return "\n".join(queries)
