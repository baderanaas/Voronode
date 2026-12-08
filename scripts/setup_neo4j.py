"""Initialize Neo4j graph schema by applying every migration in order."""

import sys
from pathlib import Path

# Add backend to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.graph.client import Neo4jClient
from voronode_logging import get_logger

logger = get_logger(__name__)

MIGRATIONS_DIR = Path(__file__).parent.parent / "backend/graph/migrations"


def migration_files() -> list[Path]:
    """Migrations in numeric order (v2 before v10); each is idempotent, so all are replayed."""
    return sorted(
        MIGRATIONS_DIR.glob("v*.cypher"),
        key=lambda path: int(path.stem[1:].split("_", 1)[0]),
    )


def main():
    logger.info("initializing_neo4j_schema")

    client = Neo4jClient()

    # Verify connectivity
    if not client.verify_connectivity():
        logger.error("cannot_connect_to_neo4j")
        sys.exit(1)

    logger.info("neo4j_connected")

    # Run migration
    for migration_path in migration_files():
        logger.info("applying_migration", migration=migration_path.name)
        client.run_migration(str(migration_path))

    logger.info("schema_created_successfully")

    # Verify constraints were created
    constraints = client.run_query("SHOW CONSTRAINTS")
    logger.info("constraints_created", count=len(constraints))

    client.close()


if __name__ == "__main__":
    main()
