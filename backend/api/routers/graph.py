"""Graph database query endpoints."""

from backend.core.logging import get_logger
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.auth.dependencies import get_current_user
from backend.core.cache import TTLCache
from backend.graph.client import Neo4jClient

router = APIRouter(prefix="/graph", tags=["graph"])

_stats_cache = TTLCache(ttl=60)
logger = get_logger(__name__)

_OWNED = (
    "({v}.user_id = $user_id"
    " OR (({v}:Contractor OR {v}:Project OR {v}:LineItem) AND {v}.user_id IS NULL))"
)

NAMED_QUERIES: dict[str, str] = {
    "All Invoices with Contracts": """
        MATCH (i:Invoice)-[r:BILLED_AGAINST]->(c:Contract)
        WHERE i.user_id = $user_id AND c.user_id = $user_id
        RETURN i, r, c
        LIMIT 50
    """,
    "Invoices and Line Items": """
        MATCH (i:Invoice)-[r:CONTAINS_ITEM]->(li:LineItem)
        WHERE i.user_id = $user_id
        RETURN i, r, li
        LIMIT 50
    """,
    "Full Invoice Relationships": f"""
        MATCH (i:Invoice)-[r]->(n)
        WHERE i.user_id = $user_id AND {_OWNED.format(v="n")}
        RETURN i, r, n
        LIMIT 100
    """,
    "Project with all Invoices": """
        MATCH (i:Invoice)-[r1:BILLED_AGAINST]->(c:Contract)-[r2:FOR_PROJECT]->(p:Project)
        WHERE i.user_id = $user_id AND c.user_id = $user_id
        RETURN p, r2, c, r1, i
        LIMIT 50
    """,
    "High-Value Invoices (>$50k)": f"""
        MATCH (i:Invoice)-[r]->(n)
        WHERE i.user_id = $user_id AND i.amount > 50000 AND {_OWNED.format(v="n")}
        RETURN i, r, n
        LIMIT 50
    """,
    "Contractors and Invoices": """
        MATCH (c:Contractor)-[r:ISSUED]->(i:Invoice)
        WHERE i.user_id = $user_id
        RETURN c, r, i
        LIMIT 50
    """,
}


class NamedQueryRequest(BaseModel):
    name: str


@router.get("/stats")
async def get_graph_stats(current_user: dict = Depends(get_current_user)):
    """Get Neo4j graph database statistics scoped to the current user."""
    user_id = current_user["id"]

    cached = _stats_cache.get(user_id)
    if cached is not None:
        logger.debug("graph_stats_cache_hit", user_id=user_id)
        return cached

    logger.debug("graph_stats_requested", user_id=user_id)
    try:
        neo4j_client = Neo4jClient()

        # Count user-scoped nodes per label
        node_results = neo4j_client.run_query(
            """
            MATCH (n)
            WHERE (n:Invoice OR n:Contract OR n:Budget OR n:BudgetLine)
              AND n.user_id = $user_id
            RETURN labels(n)[0] AS label, count(*) AS count
            """,
            parameters={"user_id": user_id},
        )

        # Count nodes not requiring isolation (Contractor, Project, LineItem)
        unscoped_results = neo4j_client.run_query(
            """
            MATCH (n)
            WHERE n:Contractor OR n:Project OR n:LineItem
            RETURN labels(n)[0] AS label, count(*) AS count
            """
        )

        # Count relationships touching the user's Invoice nodes
        rel_results = neo4j_client.run_query(
            """
            MATCH (i:Invoice)-[r]-()
            WHERE i.user_id = $user_id
            RETURN count(r) AS count
            """,
            parameters={"user_id": user_id},
        )

        all_results = node_results + unscoped_results
        stats = {
            "total_nodes": sum(r["count"] for r in node_results),
            "total_relationships": rel_results[0]["count"] if rel_results else 0,
        }
        for result in all_results:
            label = result["label"]
            if label:
                stats[f"{label.lower()}_count"] = result["count"]

        _stats_cache.set(user_id, stats)
        return stats
    except Exception as e:
        logger.error("graph_stats_failed", error=str(e))
        raise HTTPException(status_code=500, detail=f"Failed to get graph stats: {e}")


@router.get("/queries")
async def list_named_queries(_: dict = Depends(get_current_user)):
    """List the names of the queries POST /graph/query accepts."""
    return {"queries": list(NAMED_QUERIES)}


@router.post("/query")
async def query_graph(
    body: NamedQueryRequest, current_user: dict = Depends(get_current_user)
):
    """
    Run one of the server-defined NAMED_QUERIES for the current user.

    Raw Cypher is not accepted. Queries run in a read-only session.
    """
    cypher_query = NAMED_QUERIES.get(body.name)
    if cypher_query is None:
        raise HTTPException(status_code=404, detail="Unknown query name")

    user_id = current_user["id"]
    logger.debug("graph_query_requested", name=body.name, user_id=user_id)

    neo4j_client = None
    try:
        neo4j_client = Neo4jClient()
        results = neo4j_client.run_read_query(
            cypher_query, parameters={"user_id": user_id}
        )
        logger.debug("graph_query_executed", record_count=len(results))
        return {"records": results, "count": len(results)}
    except Exception as e:
        logger.error("graph_query_failed", name=body.name, error=str(e))
        raise HTTPException(status_code=500, detail="Query execution failed")
    finally:
        if neo4j_client is not None:
            neo4j_client.close()
