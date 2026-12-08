import chromadb
from chromadb.config import Settings as ChromaSettings
from chromadb.utils import embedding_functions
from typing import Optional
from backend.core.config import settings
from backend.core.logging import get_logger
from backend.core.outages import DependencyUnavailable

logger = get_logger(__name__)


def _require_owner(user_id: Optional[str]) -> None:
    """Vector documents are always written and searched for one owner."""
    if not user_id or not user_id.strip():
        raise ValueError("user_id is required for vector store access")


class ChromaDBClient:
    def __init__(self):
        """Connect to the ChromaDB server.

        chromadb reports an unreachable server as ValueError; it is raised as
        DependencyUnavailable so circuit breakers count it as an outage.
        """
        try:
            self.client = chromadb.HttpClient(
                host=settings.chromadb_host,
                port=settings.chromadb_port,
                settings=ChromaSettings(anonymized_telemetry=False),
            )
        except ValueError as e:
            raise DependencyUnavailable(str(e)) from e
        # Initialize OpenAI embedding function
        self.embedding_function = embedding_functions.OpenAIEmbeddingFunction(
            api_key=settings.openai_api_key,
            model_name=settings.openai_embedding_model,
        )
        self._init_collections()

    def _get_or_recreate_collection(self, name: str, description: str):
        """
        Get or create a collection, automatically recreating it if the stored
        embedding model doesn't match the current one (prevents dimension mismatch).
        """
        meta = {
            "description": description,
            "embedding_model": settings.openai_embedding_model,
        }
        try:
            col = self.client.get_collection(name)
            stored_model = col.metadata.get("embedding_model", "")
            if stored_model != settings.openai_embedding_model:
                logger.warning(
                    "chromadb_model_mismatch_recreating",
                    collection=name,
                    stored=stored_model,
                    current=settings.openai_embedding_model,
                )
                self.client.delete_collection(name)
                col = self.client.create_collection(
                    name=name, metadata=meta, embedding_function=self.embedding_function
                )
            else:
                # Reattach embedding function (get_collection doesn't store it)
                col = self.client.get_or_create_collection(
                    name=name, metadata=meta, embedding_function=self.embedding_function
                )
        except Exception:
            col = self.client.get_or_create_collection(
                name=name, metadata=meta, embedding_function=self.embedding_function
            )
        return col

    def _init_collections(self):
        """Create collections for different document types."""
        self.contracts_collection = self._get_or_recreate_collection(
            "contracts", "Contract text and clauses"
        )
        self.emails_collection = self._get_or_recreate_collection(
            "emails", "Email threads and communications"
        )
        self.invoices_collection = self._get_or_recreate_collection(
            "invoices", "Invoice text for semantic search"
        )

    def verify_connectivity(self) -> bool:
        """Test connection to ChromaDB"""
        try:
            self.client.heartbeat()
            return True
        except Exception as e:
            logger.error("chromadb_connection_failed", error=str(e))
            return False

    def _collection(self, collection_name: str):
        """One of the known collections; names from callers never create new ones."""
        collection_map = {
            "invoices": self.invoices_collection,
            "contracts": self.contracts_collection,
            "emails": self.emails_collection,
        }
        collection = collection_map.get(collection_name)
        if collection is None:
            raise ValueError(
                f"Unknown collection '{collection_name}'. Use one of: {', '.join(collection_map)}"
            )
        return collection

    def search(
        self,
        collection_name: str,
        query_text: str,
        n_results: int = 5,
        where: Optional[dict] = None,
        *,
        user_id: str,
    ) -> dict:
        """Semantic similarity search over user_id's documents in a collection.

        The owner filter is always applied; an extra where filter can only
        narrow the results further.
        """
        _require_owner(user_id)
        collection = self._collection(collection_name)
        owner_filter = {"user_id": {"$eq": user_id}}
        kwargs: dict = {
            "query_texts": [query_text],
            "n_results": n_results,
            "where": {"$and": [owner_filter, where]} if where else owner_filter,
        }
        return collection.query(**kwargs)

    def add_document(
        self, collection_name: str, doc_id: str, text: str, metadata: dict, *, user_id: str
    ):
        """Add or replace a document owned by user_id.

        The owner is written into the metadata (and wins over any user_id
        already in it) so search can filter on it, and into the stored id so
        two users' documents with the same doc_id never replace each other.
        Upsert makes re-embedding the same document, e.g. after a quarantine
        resume, an update instead of an error.
        """
        _require_owner(user_id)
        collection = self._collection(collection_name)
        collection.upsert(
            ids=[f"{user_id}:{doc_id}"],
            documents=[text],
            metadatas=[{**metadata, "user_id": user_id}],
        )
