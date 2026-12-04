"""Unit tests: chat endpoints and ConversationStore enforce conversation ownership."""

from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routers import chat
from backend.auth.dependencies import get_current_user
from backend.memory import conversation_store
from backend.memory.conversation_store import ConversationStore


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(chat.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {
        "id": "user-a",
        "username": "alice",
    }
    return TestClient(app)


@pytest.fixture
def store():
    instance = Mock()
    instance.get_recent_messages.return_value = []
    with patch.object(chat, "ConversationStore", return_value=instance):
        yield instance


@pytest.fixture
def mem0():
    instance = Mock()
    instance.search = AsyncMock(return_value="")
    instance.add_turn = AsyncMock()
    with patch.object(chat, "Mem0Client", return_value=instance):
        yield instance


@pytest.fixture
def graph():
    instance = Mock()
    instance.invoke.return_value = {"route": "generic_response", "final_response": "hello"}
    instance.stream.return_value = iter([{"responder": {"final_response": "hello"}}])
    with patch.object(chat, "create_multi_agent_graph", return_value=instance):
        yield instance


@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream"])
def test_foreign_conversation_returns_404_without_touching_messages(
    client, store, mem0, graph, path
):
    store.get_conversation.return_value = None

    response = client.post(path, data={"message": "hi", "conversation_id": "conv-b"})

    assert response.status_code == 404
    store.get_conversation.assert_called_once_with("conv-b", user_id="user-a")
    store.get_recent_messages.assert_not_called()
    store.add_message.assert_not_called()
    graph.invoke.assert_not_called()
    graph.stream.assert_not_called()


@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream"])
def test_owned_conversation_loads_history_and_persists_with_user_id(
    client, store, mem0, graph, path
):
    store.get_conversation.return_value = {"id": "conv-a", "title": "Existing"}

    response = client.post(path, data={"message": "hi", "conversation_id": "conv-a"})

    assert response.status_code == 200
    _ = response.text
    store.get_recent_messages.assert_called_once()
    assert store.get_recent_messages.call_args.kwargs["user_id"] == "user-a"
    assert store.add_message.call_count == 2
    for call in store.add_message.call_args_list:
        assert call.args[0] == "conv-a"
        assert call.kwargs["user_id"] == "user-a"


@pytest.mark.parametrize("path", ["/api/chat", "/api/chat/stream"])
def test_empty_conversation_id_skips_history_and_persistence(
    client, store, mem0, graph, path
):
    response = client.post(path, data={"message": "hi"})

    assert response.status_code == 200
    _ = response.text
    store.get_conversation.assert_not_called()
    store.get_recent_messages.assert_not_called()
    store.add_message.assert_not_called()


@pytest.fixture
def conn():
    pool = MagicMock()
    connection = pool.connection.return_value.__enter__.return_value
    with patch.object(conversation_store, "get_pool", return_value=pool):
        yield connection


def test_add_message_scopes_insert_to_owner(conn):
    conn.execute.return_value.rowcount = 1

    result = ConversationStore().add_message("conv-a", "user", "hi", user_id="user-a")

    sql, params = conn.execute.call_args_list[0].args
    assert "EXISTS" in sql and "user_id = %s" in sql
    assert params[-2:] == ("conv-a", "user-a")
    update_sql, update_params = conn.execute.call_args_list[1].args
    assert "user_id = %s" in update_sql
    assert update_params[-1] == "user-a"
    assert result["conversation_id"] == "conv-a"


def test_add_message_returns_none_for_foreign_conversation(conn):
    conn.execute.return_value.rowcount = 0

    result = ConversationStore().add_message("conv-b", "user", "hi", user_id="user-a")

    assert result is None
    assert conn.execute.call_count == 1


def test_get_recent_messages_joins_on_owner(conn):
    conn.execute.return_value.fetchall.return_value = [{"role": "user", "content": "hi"}]

    result = ConversationStore().get_recent_messages("conv-a", limit=5, user_id="user-a")

    sql, params = conn.execute.call_args.args
    assert "JOIN conversations c" in sql and "c.user_id = %s" in sql
    assert params == ("user-a", "conv-a", 5)
    assert result == [{"role": "user", "content": "hi"}]


def test_get_all_messages_joins_on_owner(conn):
    conn.execute.return_value.fetchall.return_value = []

    ConversationStore().get_all_messages("conv-a", user_id="user-a")

    sql, params = conn.execute.call_args.args
    assert "JOIN conversations c" in sql and "c.user_id = %s" in sql
    assert params == ("user-a", "conv-a")
