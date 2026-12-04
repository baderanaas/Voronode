"""The Streamlit API client never serves one session's cached data to another."""

from unittest.mock import Mock, patch

import pytest

from frontend.utils import api_client as api_module
from frontend.utils.api_client import APIClient
from frontend.utils.session import login, logout


class _Session(dict):
    """Stand-in for one browser session's st.session_state."""


@pytest.fixture
def sessions():
    """Two isolated sessions; switch the active one with activate(name)."""
    store = {"a": _Session(), "b": _Session()}
    active = {"name": "a"}

    class _State:
        def __getattr__(self, attr):
            return getattr(store[active["name"]], attr)

    with patch.object(api_module.st, "session_state", _State()):
        yield store, lambda name: active.update(name=name)


def _client(token, payload):
    client = APIClient(base_url="http://backend")
    client.token = token
    client._request = Mock(return_value=Mock(json=Mock(return_value=payload)))
    return client


def test_sessions_do_not_share_cached_responses(sessions):
    """User B's identical request is fetched for B, not served from A's cache."""
    _, activate = sessions
    activate("a")
    a = _client("token-a", [{"document_id": "a-doc"}])
    assert a.list_quarantined_workflows() == [{"document_id": "a-doc"}]

    activate("b")
    b = _client("token-b", [{"document_id": "b-doc"}])
    assert b.list_quarantined_workflows() == [{"document_id": "b-doc"}]
    b._request.assert_called_once()


def test_cache_hits_within_one_session(sessions):
    """Repeat calls inside the TTL reuse the response."""
    _, activate = sessions
    activate("a")
    a = _client("token-a", {"id": "inv-1"})
    a.get_invoice("inv-1")
    a.get_invoice("inv-1")
    a._request.assert_called_once()


def test_new_login_in_same_session_misses_cache(sessions):
    """A different token in the same browser session fetches fresh data."""
    _, activate = sessions
    activate("a")
    first = _client("token-a", {"id": "x"})
    first.get_contract("CT-1")
    second = _client("token-c", {"id": "y"})
    assert second.get_contract("CT-1") == {"id": "y"}


def test_clear_cache_empties_only_current_session(sessions):
    """Logout clears this session's cache and leaves others alone."""
    store, activate = sessions
    activate("a")
    _client("token-a", []).list_workflows()
    activate("b")
    _client("token-b", []).list_workflows()

    APIClient.clear_cache()

    assert api_module._SESSION_CACHE_KEY not in store["b"]
    assert api_module._SESSION_CACHE_KEY in store["a"]


class _Clock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now


def test_entries_expire_after_ttl(sessions):
    """A response older than its TTL is fetched again."""
    _, activate = sessions
    activate("a")
    a = _client("token-a", [])
    clock = _Clock()
    with patch.object(api_module.time, "monotonic", clock):
        a.list_workflows()
        clock.now += 5
        a.list_workflows()
        assert a._request.call_count == 1
        clock.now += 60
        a.list_workflows()
    assert a._request.call_count == 2


def test_same_args_different_tokens_fetch_twice(sessions):
    """The token is part of the key: one store, two tokens, two fetches."""
    store, activate = sessions
    activate("a")
    _client("token-a", {"id": "a"}).get_invoice("inv-1")
    second = _client("token-b", {"id": "b"})
    assert second.get_invoice("inv-1") == {"id": "b"}
    second._request.assert_called_once()
    assert len(store["a"][api_module._SESSION_CACHE_KEY]) == 2


def test_different_params_use_different_keys(sessions):
    """Same endpoint with other params is a separate entry."""
    _, activate = sessions
    activate("a")
    a = _client("token-a", [])
    a._cached_get(60, "/x", {"q": 1})
    a._cached_get(60, "/x", {"q": 2})
    a._cached_get(60, "/x", {"q": 1})
    assert a._request.call_count == 2


def test_expired_entries_are_swept_on_next_fetch(sessions):
    """A fetch drops entries already past their TTL."""
    store, activate = sessions
    activate("a")
    a = _client("token-a", [])
    clock = _Clock()
    with patch.object(api_module.time, "monotonic", clock):
        a._cached_get(10, "/old")
        clock.now += 11
        a._cached_get(10, "/new")
    keys = [k[1] for k in store["a"][api_module._SESSION_CACHE_KEY]]
    assert keys == ["/new"]


def test_graph_stats_and_analytics_are_token_keyed(sessions):
    """Page stats go through the per-session cache, so a new token misses."""
    _, activate = sessions
    activate("a")
    _client("token-a", {"n": 1}).get_graph_stats()
    _client("token-a", {"n": 1}).get_analytics_dashboard()
    other = _client("token-b", {"n": 2})
    assert other.get_graph_stats() == {"n": 2}
    assert other.get_analytics_dashboard() == {"n": 2}
    assert other._request.call_count == 2


def test_failed_fetch_is_not_cached(sessions):
    """An error is raised to the page and the next call tries again."""
    _, activate = sessions
    activate("a")
    a = _client("token-a", {"id": "inv-1"})
    ok = a._request.return_value
    a._request.side_effect = [RuntimeError("backend down"), ok]
    with pytest.raises(RuntimeError):
        a.get_invoice("inv-1")
    assert a.get_invoice("inv-1") == {"id": "inv-1"}


def test_cached_value_is_not_shared_by_reference(sessions):
    """Editing a returned result does not change what the cache serves next."""
    _, activate = sessions
    activate("a")
    a = _client("token-a", [{"status": "quarantined"}])
    a.list_workflows()[0]["status"] = "approved"
    assert a.list_workflows() == [{"status": "quarantined"}]


def test_logout_clears_tokens_and_cache(sessions):
    """Logout wipes the token on the session and on the shared client."""
    store, activate = sessions
    activate("a")
    client = _client("token-a", [])
    client.list_workflows()
    state = {
        "token": "token-a",
        "api": client,
        "chat_messages": [1],
        "username": "alice",
        "current_conversation_id": "conv-a",
        "conversations": [2],
    }

    logout(state)

    assert state == {
        "token": None,
        "api": client,
        "chat_messages": [],
        "current_conversation_id": None,
        "conversations": [],
    }
    assert client.token is None
    assert api_module._SESSION_CACHE_KEY not in store["a"]


def test_logout_drops_pending_stream_and_session_id(sessions):
    """An interrupted stream cannot be replayed under the next user's token."""
    _, activate = sessions
    activate("a")
    state = {
        "token": "token-a",
        "pending_input": {"user_input": "secret", "pending_files": [], "conversation_id": "c"},
        "session_id": "session_a",
    }

    logout(state)

    assert "pending_input" not in state
    assert "session_id" not in state


def test_login_clears_cache_and_conversation_state(sessions):
    """A new login starts with no cached data or old chat from the last user."""
    store, activate = sessions
    activate("a")
    _client("token-a", []).list_workflows()
    state = {
        "chat_messages": [1],
        "conversations": [2],
        "pending_input": {"user_input": "from alice", "pending_files": [], "conversation_id": "c"},
        "session_id": "session_a",
    }

    login(state, "token-b", "bob")

    assert state == {"token": "token-b", "username": "bob"}
    assert api_module._SESSION_CACHE_KEY not in store["a"]
