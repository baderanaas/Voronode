"""Vector documents carry their owner, and search only ever returns the caller's."""

from unittest.mock import Mock, patch

import pytest

from backend.vector.client import ChromaDBClient


def _embed_state(neo4j_id):
    return {
        "document_id": "d1",
        "user_id": "user-a",
        "neo4j_id": neo4j_id,
        "extracted_data": {"invoice_number": "1", "total_amount": 10, "line_items": []},
    }


@pytest.fixture
def chroma():
    """ChromaDBClient with no server: every collection is one recording mock."""
    collection = Mock()
    collection.query.return_value = {"documents": [[]], "metadatas": [[]], "distances": [[]]}
    with patch("backend.vector.client.chromadb.HttpClient") as http, patch(
        "backend.vector.client.embedding_functions.OpenAIEmbeddingFunction"
    ):
        http.return_value.get_collection.return_value = collection
        http.return_value.get_or_create_collection.return_value = collection
        http.return_value.create_collection.return_value = collection
        collection.metadata = {}
        yield ChromaDBClient(), collection


def test_add_document_stores_owner(chroma):
    client, collection = chroma

    client.add_document("invoices", "inv-1", "text", {"invoice_number": "1"}, user_id="user-a")

    kwargs = collection.upsert.call_args.kwargs
    assert kwargs["ids"] == ["user-a:inv-1"]
    assert kwargs["metadatas"] == [{"invoice_number": "1", "user_id": "user-a"}]


def test_add_document_owner_cannot_be_overridden_by_metadata(chroma):
    client, collection = chroma

    client.add_document("invoices", "inv-1", "text", {"user_id": "user-b"}, user_id="user-a")

    assert collection.upsert.call_args.kwargs["metadatas"][0]["user_id"] == "user-a"


@pytest.mark.parametrize("owner", [None, ""])
def test_add_document_refuses_without_owner(chroma, owner):
    client, collection = chroma

    with pytest.raises(ValueError, match="user_id"):
        client.add_document("invoices", "inv-1", "text", {}, user_id=owner)
    collection.upsert.assert_not_called()


def test_same_doc_id_from_two_owners_gets_two_entries(chroma):
    client, collection = chroma

    client.add_document("invoices", "inv-1", "a", {}, user_id="user-a")
    client.add_document("invoices", "inv-1", "b", {}, user_id="user-b")

    ids = [c.kwargs["ids"][0] for c in collection.upsert.call_args_list]
    assert ids == ["user-a:inv-1", "user-b:inv-1"]


def test_embed_node_falls_back_to_document_id_when_neo4j_id_is_none():
    from backend.ingestion.pipeline import nodes

    state = _embed_state(neo4j_id=None)
    with patch.object(nodes, "ChromaDBClient") as client_cls:
        nodes.embed_vector_node(state)

    assert client_cls.return_value.add_document.call_args.kwargs["doc_id"] == "d1"


def test_search_always_filters_by_owner(chroma):
    client, collection = chroma

    client.search("invoices", "electrical", user_id="user-a")

    assert collection.query.call_args.kwargs["where"] == {"user_id": {"$eq": "user-a"}}


def test_search_combines_extra_filter_with_owner(chroma):
    client, collection = chroma

    client.search("invoices", "x", user_id="user-a", where={"user_id": {"$eq": "user-b"}})

    where = collection.query.call_args.kwargs["where"]
    assert where == {"$and": [{"user_id": {"$eq": "user-a"}}, {"user_id": {"$eq": "user-b"}}]}


@pytest.mark.parametrize("owner", [None, ""])
def test_search_refuses_without_owner(chroma, owner):
    client, collection = chroma

    with pytest.raises(ValueError, match="user_id"):
        client.search("invoices", "x", user_id=owner)
    collection.query.assert_not_called()


def test_search_rejects_unknown_collection(chroma):
    client, collection = chroma

    with pytest.raises(ValueError, match="collection"):
        client.search("anything_the_llm_says", "x", user_id="user-a")


def test_embed_node_tags_invoice_with_owner():
    from backend.ingestion.pipeline import nodes

    state = _embed_state(neo4j_id="inv-1")
    with patch.object(nodes, "ChromaDBClient") as client_cls:
        nodes.embed_vector_node(state)

    kwargs = client_cls.return_value.add_document.call_args.kwargs
    assert kwargs["user_id"] == "user-a"
    assert kwargs["doc_id"] == "inv-1"


def test_vector_search_tool_requires_owner():
    with patch("backend.agents.tools.vector_search_tool.ChromaDBClient"):
        from backend.agents.tools.vector_search_tool import VectorSearchTool

        tool = VectorSearchTool()

    with pytest.raises(TypeError):
        tool.run(query="x")


def test_vector_search_tool_passes_owner_to_client():
    with patch("backend.agents.tools.vector_search_tool.ChromaDBClient") as client_cls:
        from backend.agents.tools.vector_search_tool import VectorSearchTool

        client_cls.return_value.search.return_value = {"documents": [[]]}
        VectorSearchTool().run(query="x", user_id="user-a")

    assert client_cls.return_value.search.call_args.kwargs["user_id"] == "user-a"


def test_owner_filter_isolates_users_in_real_chromadb():
    """The where filters ChromaDBClient builds really isolate owners in chromadb."""
    import chromadb

    collection = chromadb.EphemeralClient().create_collection("owner_filter_check")
    collection.add(
        ids=["user-a:1", "user-b:1", "legacy"],
        embeddings=[[1.0, 0.0], [1.0, 0.0], [1.0, 0.0]],
        metadatas=[
            {"user_id": "user-a", "kind": "x"},
            {"user_id": "user-b", "kind": "x"},
            {"kind": "x"},
        ],
    )
    owner = {"user_id": {"$eq": "user-a"}}

    plain = collection.query(query_embeddings=[[1.0, 0.0]], n_results=3, where=owner)
    combined = collection.query(
        query_embeddings=[[1.0, 0.0]],
        n_results=3,
        where={"$and": [owner, {"user_id": {"$eq": "user-b"}}]},
    )

    assert plain["ids"] == [["user-a:1"]]
    assert combined["ids"] == [[]]


@pytest.mark.parametrize("owner", [None, "", "   "])
def test_mem0_refuses_without_owner(owner):
    import asyncio

    from backend.memory.mem0_client import Mem0Client

    client = Mem0Client.__new__(Mem0Client)
    client._memory = Mock()

    with pytest.raises(ValueError, match="user_id"):
        asyncio.run(client.search("q", user_id=owner))
    with pytest.raises(ValueError, match="user_id"):
        asyncio.run(client.add_turn([], user_id=owner))
    client._memory.search.assert_not_called()
    client._memory.add.assert_not_called()
