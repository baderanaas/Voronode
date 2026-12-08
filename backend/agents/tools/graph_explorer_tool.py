"""
GraphExplorerTool - Explore relationships in Neo4j graph.

Domain tool for traversing and discovering relationships between entities
(invoices, contractors, projects, contracts, budgets).
"""

from backend.core.logging import get_logger
from backend.core.outages import OUTAGE_ERRORS
from typing import Dict, Any, Optional

from backend.graph.client import get_shared_neo4j_client

logger = get_logger(__name__)

SHARED_LABELS = frozenset({"Contractor", "Project"})
"""Nodes every user sees; they carry no user_id."""

OWNED_LABELS = frozenset({"Invoice", "Contract", "Budget", "BudgetLine", "LineItem"})
"""Nodes visible only to their owner. LineItem has no user_id of its own and
belongs to whoever owns the Invoice that contains it."""


def _visible_to_owner(var: str) -> str:
    """Cypher condition: node `var` is shared or owned by $user_id."""
    return (
        f"({var}:Contractor OR {var}:Project OR {var}.user_id = $user_id"
        f" OR ({var}:LineItem AND EXISTS {{"
        f" MATCH (:Invoice {{user_id: $user_id}})-[:CONTAINS_ITEM]->({var}) }}))"
    )


class GraphExplorerTool:
    """
    Tool for exploring graph relationships.

    Capabilities:
    - Find related entities (contractor's invoices, project's contracts, etc.)
    - Traverse relationships (multi-hop queries)
    - Discover connections
    - Relationship statistics
    """

    def __init__(self):
        """Initialize with Neo4j client."""
        self.neo4j_client = get_shared_neo4j_client()

    def run(
        self,
        query: str = "",
        action: str = "",
        context: Optional[Dict[str, Any]] = None,
        entity_id: Optional[str] = None,
        entity_type: Optional[str] = None,
        *,
        user_id: str,
    ) -> Dict[str, Any]:
        """
        Explore graph relationships.

        Args:
            query: User's original query
            action: What to explore (e.g., "Find all invoices for contractor X")
            context: Previous results
            entity_id: Specific entity ID to explore from
            entity_type: Type of entity (Invoice, Contractor, Project, etc.)
            user_id: Owner; only their nodes and shared nodes are returned

        Returns:
            {
                "entity": {...},  # Source entity
                "relationships": [...],  # Related entities
                "count": 5,
                "status": "success" | "failed"
            }
        """
        if not user_id or not user_id.strip():
            raise ValueError("GraphExplorerTool.run requires a user_id")

        logger.debug("graph_explorer_executing", action=action[:100])

        # Determine exploration type from action
        action_lower = action.lower()

        try:
            if "contractor" in action_lower and "invoice" in action_lower:
                return self._find_contractor_invoices(action, context, user_id)

            elif "project" in action_lower and "invoice" in action_lower:
                return self._find_project_invoices(action, context, user_id)

            elif "project" in action_lower and "contract" in action_lower:
                return self._find_project_contracts(action, context, user_id)

            elif "contractor" in action_lower and "contract" in action_lower:
                return self._find_contractor_contracts(action, context, user_id)

            elif "project" in action_lower and "budget" in action_lower:
                return self._find_project_budget(action, context, user_id)

            else:
                # Generic relationship exploration
                return self._explore_generic(action, entity_id, entity_type, user_id)

        except OUTAGE_ERRORS:
            raise
        except Exception as e:
            logger.error("graph_explorer_failed", error=str(e), action=action)
            return {
                "error": str(e),
                "action": action,
                "status": "failed",
            }

    def _find_contractor_invoices(self, action: str, context: Optional[Dict], user_id: str) -> Dict[str, Any]:
        """Find all invoices for a contractor."""
        # Extract contractor ID or name from action or context
        contractor_id = self._extract_entity_id(action, context, "contractor")

        if not contractor_id:
            return {
                "error": "Could not identify contractor from context",
                "status": "failed",
            }

        cypher = """
        MATCH (c:Contractor)-[:ISSUED]->(i:Invoice)
        WHERE (c.id = $contractor_id OR c.name CONTAINS $contractor_id)
          AND i.user_id = $user_id
        RETURN i, c
        LIMIT 100
        """

        results = self.neo4j_client.run_read_query(cypher, {"contractor_id": contractor_id, "user_id": user_id})

        return {
            "exploration": "contractor invoices",
            "contractor_id": contractor_id,
            "invoices": results,
            "count": len(results),
            "status": "success",
        }

    def _find_project_invoices(self, action: str, context: Optional[Dict], user_id: str) -> Dict[str, Any]:
        """Find all invoices for a project."""
        project_id = self._extract_entity_id(action, context, "project")

        if not project_id:
            return {
                "error": "Could not identify project from context",
                "status": "failed",
            }

        cypher = """
        MATCH (i:Invoice)-[:BILLED_AGAINST]->(ct:Contract)-[:FOR_PROJECT]->(p:Project)
        WHERE (p.id = $project_id OR p.name CONTAINS $project_id)
          AND i.user_id = $user_id AND ct.user_id = $user_id
        RETURN i, p
        LIMIT 100
        """

        results = self.neo4j_client.run_read_query(cypher, {"project_id": project_id, "user_id": user_id})

        return {
            "exploration": "project invoices",
            "project_id": project_id,
            "invoices": results,
            "count": len(results),
            "status": "success",
        }

    def _find_project_contracts(self, action: str, context: Optional[Dict], user_id: str) -> Dict[str, Any]:
        """Find all contracts for a project."""
        project_id = self._extract_entity_id(action, context, "project")

        if not project_id:
            return {"error": "Could not identify project", "status": "failed"}

        cypher = """
        MATCH (c:Contract)-[:FOR_PROJECT]->(p:Project)
        WHERE (p.id = $project_id OR p.name CONTAINS $project_id)
          AND c.user_id = $user_id
        RETURN c, p
        LIMIT 100
        """

        results = self.neo4j_client.run_read_query(cypher, {"project_id": project_id, "user_id": user_id})

        return {
            "exploration": "project contracts",
            "project_id": project_id,
            "contracts": results,
            "count": len(results),
            "status": "success",
        }

    def _find_contractor_contracts(self, action: str, context: Optional[Dict], user_id: str) -> Dict[str, Any]:
        """Find all contracts for a contractor."""
        contractor_id = self._extract_entity_id(action, context, "contractor")

        if not contractor_id:
            return {"error": "Could not identify contractor", "status": "failed"}

        cypher = """
        MATCH (c:Contractor)-[:HAS_CONTRACT]->(contract:Contract)
        WHERE (c.id = $contractor_id OR c.name CONTAINS $contractor_id)
          AND contract.user_id = $user_id
        RETURN contract, c
        LIMIT 100
        """

        results = self.neo4j_client.run_read_query(cypher, {"contractor_id": contractor_id, "user_id": user_id})

        return {
            "exploration": "contractor contracts",
            "contractor_id": contractor_id,
            "contracts": results,
            "count": len(results),
            "status": "success",
        }

    def _find_project_budget(self, action: str, context: Optional[Dict], user_id: str) -> Dict[str, Any]:
        """Find budget for a project."""
        project_id = self._extract_entity_id(action, context, "project")

        if not project_id:
            return {"error": "Could not identify project", "status": "failed"}

        cypher = """
        MATCH (p:Project)-[:HAS_BUDGET]->(b:Budget)-[:HAS_LINE]->(bl:BudgetLine)
        WHERE (p.id = $project_id OR p.name CONTAINS $project_id)
          AND b.user_id = $user_id AND bl.user_id = $user_id
        RETURN b, bl, p
        LIMIT 100
        """

        results = self.neo4j_client.run_read_query(cypher, {"project_id": project_id, "user_id": user_id})

        return {
            "exploration": "project budget",
            "project_id": project_id,
            "budget": results,
            "count": len(results),
            "status": "success",
        }

    def _explore_generic(
        self,
        action: str,
        entity_id: Optional[str],
        entity_type: Optional[str],
        user_id: str,
    ) -> Dict[str, Any]:
        """Generic relationship exploration.

        entity_type must be a known label: it is part of the query text, not
        a parameter. The start node and every related node must be shared
        (Contractor, Project) or owned by user_id, so a shared contractor
        never exposes other users' invoices or contracts.
        """
        if not entity_id or not entity_type:
            return {
                "error": "Generic exploration requires entity_id and entity_type",
                "status": "failed",
            }
        if entity_type not in SHARED_LABELS | OWNED_LABELS:
            return {"error": f"Unknown entity type: {entity_type}", "status": "failed"}

        cypher = f"""
        MATCH (n:{entity_type})
        WHERE n.id = $entity_id AND {_visible_to_owner("n")}
        OPTIONAL MATCH (n)-[r]-(related)
        WHERE {_visible_to_owner("related")}
        RETURN n, type(r) as relationship_type, related
        LIMIT 50
        """

        results = self.neo4j_client.run_read_query(cypher, {"entity_id": entity_id, "user_id": user_id})

        return {
            "exploration": "generic relationships",
            "entity_id": entity_id,
            "entity_type": entity_type,
            "relationships": results,
            "count": len(results),
            "status": "success",
        }

    def _extract_entity_id(
        self,
        action: str,
        context: Optional[Dict],
        entity_type: str,
    ) -> Optional[str]:
        """
        Extract entity ID from action or context.

        Args:
            action: Action string
            context: Previous results
            entity_type: Type of entity to extract (contractor, project, etc.)

        Returns:
            Entity ID or name if found, None otherwise
        """
        # Try to extract from action text
        import re

        # Look for ID patterns (e.g., "PRJ-001", "CONT-001", "INV-001")
        id_pattern = r'[A-Z]{3,4}-\d{3,4}'
        id_match = re.search(id_pattern, action)
        if id_match:
            return id_match.group(0)

        # Look for entity name in quotes
        name_pattern = r'"([^"]+)"'
        name_match = re.search(name_pattern, action)
        if name_match:
            return name_match.group(1)

        # Try to extract from context (previous results)
        if context and context.get("previous_results"):
            for result in context["previous_results"]:
                if result.get("status") == "success":
                    # Look for entity_type in results
                    if "results" in result:
                        for record in result["results"]:
                            if f"{entity_type}_id" in record:
                                return record[f"{entity_type}_id"]
                            if "id" in record:
                                return record["id"]
                            if "name" in record:
                                return record["name"]

        return None
