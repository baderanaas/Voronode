"""Health check endpoint."""

import threading
import time
from datetime import datetime, timezone

from backend.core.logging import get_logger
from fastapi import APIRouter

from backend.api.schemas import HealthResponse
from backend.graph.client import Neo4jClient
from backend.vector.client import ChromaDBClient

router = APIRouter(tags=["health"])
logger = get_logger(__name__)

_chroma_client: "ChromaDBClient | None" = None
_chroma_lock = threading.Lock()
_chroma_failed_at: float | None = None

CHROMA_RETRY_SECONDS = 30


def _chroma_reachable() -> bool:
    """Whether ChromaDB answers, connecting on first use.

    The client is built here rather than at import so the API starts while
    Chroma is down; health then reports chromadb as False until it is back.
    After a failed connect it waits CHROMA_RETRY_SECONDS before trying again,
    so health checks stay fast while Chroma is down.
    """
    global _chroma_client, _chroma_failed_at
    with _chroma_lock:
        if _chroma_client is None:
            if _chroma_failed_at is not None and (
                time.monotonic() - _chroma_failed_at < CHROMA_RETRY_SECONDS
            ):
                return False
            try:
                _chroma_client = ChromaDBClient()
            except Exception as exc:
                _chroma_failed_at = time.monotonic()
                logger.warning("health_chroma_unreachable", error=str(exc))
                return False
    return _chroma_client.verify_connectivity()


@router.get("/health", response_model=HealthResponse)
def health_check():
    """Check service connectivity."""
    neo4j_client = Neo4jClient()
    services_status = {
        "neo4j": neo4j_client.verify_connectivity(),
        "chromadb": _chroma_reachable(),
    }
    overall_status = "healthy" if all(services_status.values()) else "degraded"
    if overall_status == "degraded":
        logger.warning("health_check_degraded", services=services_status)
    return HealthResponse(
        status=overall_status,
        services=services_status,
        timestamp=datetime.now(timezone.utc),
    )
