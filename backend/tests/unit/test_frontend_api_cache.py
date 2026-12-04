"""The Streamlit API client never serves one session's cached data to another."""

from unittest.mock import Mock, patch

import pytest

from frontend.utils import api_client as api_module
from frontend.utils.api_client import APIClient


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


def test_entries_expire_after_ttl(sessions):
    """A response older than its TTL is fetched again."""
    _, activate = sessions
    activate("a")
    a = _client("token-a", [])
    with patch.object(api_module.time, "monotonic", side_effect=[100.0, 105.0, 120.0, 121.0]):
        a.list_workflows()
        a.list_workflows()
        a.list_workflows()
    assert a._request.call_count == 2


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


def test_logout_clears_page_level_stats(sessions):
    """Per-page stat caches go too, so the next user never sees them."""
    store, activate = sessions
    activate("a")
    _client("token-a", []).list_workflows()
    for key in api_module._PAGE_CACHE_KEYS:
        store["a"][key] = "user-a data"

    APIClient.clear_user_data()

    assert not set(store["a"]) & {api_module._SESSION_CACHE_KEY, *api_module._PAGE_CACHE_KEYS}
