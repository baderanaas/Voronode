"""
API Client for Voronode Backend

Centralized client for all FastAPI endpoints with error handling, caching, and retry logic.
"""

import copy
import os
import requests
from typing import Dict, List, Optional, Any
import streamlit as st
from pathlib import Path
import time


_SESSION_CACHE_KEY = "_api_response_cache"
_PAGE_CACHE_KEYS = (
    "_analytics_data",
    "_analytics_cached_at",
    "_graph_stats",
    "_graph_stats_cached_at",
    "_risk_stats",
    "_risk_stats_at",
)


class APIClient:
    """Client for interacting with Voronode FastAPI backend."""

    def __init__(self, base_url: str = os.environ.get("BACKEND_URL", "http://localhost:8080")):
        self.base_url = base_url
        self.timeout = 3600
        self.token: str | None = None

    def _cached(self, ttl: float, args: tuple, fetch):
        """
        Return fetch() through a short-lived cache private to this browser session.

        st.cache_data is shared by every session on the server and ignores the
        client, so it would hand one user's workflows or invoices to another.
        The key includes the token, so logging in as someone else misses too.
        """
        cache = st.session_state.setdefault(_SESSION_CACHE_KEY, {})
        full_key = (self.token, *args)
        hit = cache.get(full_key)
        if hit is not None and time.monotonic() < hit[0]:
            return copy.deepcopy(hit[1])
        value = fetch()
        now = time.monotonic()
        for stale in [k for k, (expires, _) in cache.items() if expires <= now]:
            del cache[stale]
        cache[full_key] = (now + ttl, value)
        return copy.deepcopy(value)

    def _cached_get(self, ttl: float, endpoint: str, params: Optional[dict] = None):
        """GET endpoint as JSON through this session's private cache."""
        frozen = tuple(sorted((params or {}).items()))

        def fetch():
            return self._request("GET", endpoint, params=params or {}).json()

        return self._cached(ttl, (endpoint, frozen), fetch)

    def _auth_headers(self) -> dict:
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}
        return {}

    def _request(self, method: str, endpoint: str, **kwargs) -> requests.Response:
        """Make HTTP request with error handling."""
        url = f"{self.base_url}{endpoint}"
        kwargs.setdefault("timeout", self.timeout)
        if self.token:
            existing = kwargs.get("headers", {})
            kwargs["headers"] = {**self._auth_headers(), **existing}

        try:
            response = requests.request(method, url, **kwargs)
            response.raise_for_status()
            return response
        except requests.exceptions.ConnectionError:
            st.error(f"❌ Cannot connect to backend at {self.base_url}")
            st.info(
                "Make sure the FastAPI server is running: `uvicorn backend.main:app --reload`"
            )
            raise
        except requests.exceptions.Timeout:
            st.error(f"⏱️ Request timed out after {self.timeout}s")
            raise
        except requests.exceptions.HTTPError as e:
            st.error(f"❌ API Error: {e.response.status_code} - {e.response.text}")
            raise

    # Health & Status
    def health_check(self) -> Dict[str, Any]:
        """Check API health status."""
        response = self._request("GET", "/api/health")
        return response.json()

    # Workflow Management
    def list_workflows(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """List all workflows, optionally filtered by status."""
        return self._cached_get(10, "/api/workflows", {"status": status} if status else None)

    def get_workflow(self, workflow_id: str) -> Dict[str, Any]:
        """Get detailed workflow information."""
        return self._cached_get(10, f"/api/workflows/{workflow_id}")

    def list_quarantined_workflows(self) -> List[Dict[str, Any]]:
        """Get all workflows in quarantine."""
        return self._cached_get(10, "/api/workflows/quarantined")

    def resume_workflow(
        self,
        workflow_id: str,
        action: str,
        corrections: Optional[Dict[str, Any]] = None,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Resume a quarantined workflow with human decision."""
        # Convert action to approved boolean
        approved = action == "approve"

        payload = {
            "approved": approved,
            "corrections": corrections or {},
            "notes": notes or "",
        }
        response = self._request(
            "POST", f"/api/workflows/{workflow_id}/resume", json=payload
        )
        return response.json()

    # Graph Queries
    @st.cache_data(ttl=300)
    def list_graph_queries(_self) -> List[str]:
        """
        Names of the server-defined graph queries.

        Kept in the server-wide st.cache_data on purpose: the list is identical
        for every user and holds no user data.
        """
        response = _self._request("GET", "/api/graph/queries")
        return response.json().get("queries", [])

    def query_graph(self, name: str) -> Dict[str, Any]:
        """Run a server-defined graph query by name."""
        response = self._request("POST", "/api/graph/query", json={"name": name})
        return response.json()

    def get_graph_stats(self) -> Dict[str, Any]:
        """Get graph database statistics."""
        response = self._request("GET", "/api/graph/stats")
        return response.json()

    def get_project_graph(self, project_id: str) -> Dict[str, Any]:
        """Get subgraph for a specific project."""
        return self._cached_get(120, f"/api/graph/project/{project_id}")

    # Analytics
    def get_analytics_dashboard(self) -> Dict[str, Any]:
        """Get all analytics dashboard data in one request."""
        response = self._request("GET", "/api/analytics/dashboard")
        return response.json()

    # Invoice Data
    def get_invoice(self, invoice_id: str) -> Dict[str, Any]:
        """Get invoice details by ID."""
        return self._cached_get(30, f"/api/invoices/{invoice_id}")

    def list_invoices(self, limit: int = 100) -> List[Dict[str, Any]]:
        """List recent invoices."""
        return self._cached_get(30, "/api/invoices", {"limit": limit})

    # Contract Data
    def get_contract(self, contract_id: str) -> Dict[str, Any]:
        """Get contract details."""
        return self._cached_get(300, f"/api/contracts/{contract_id}")

    def get_budget(self, budget_id: str) -> Dict[str, Any]:
        """Get budget details."""
        response = self._request("GET", f"/api/budgets/{budget_id}")
        return response.json()

    def get_project_budgets(self, project_id: str) -> Dict[str, Any]:
        """Get all budgets for a project."""
        response = self._request("GET", f"/api/budgets/project/{project_id}")
        return response.json()

    def get_budget_variance(self, budget_id: str) -> Dict[str, Any]:
        """Get budget variance analysis."""
        response = self._request("GET", f"/api/budgets/{budget_id}/variance")
        return response.json()

    # Authentication
    def login(self, username: str, password: str) -> str:
        """POST /api/auth/login. Returns access_token."""
        response = self._request(
            "POST",
            "/api/auth/login",
            data={"username": username, "password": password},
        )
        token = response.json()["access_token"]
        self.token = token
        return token

    def register(self, username: str, password: str) -> str:
        """POST /api/auth/register. Returns access_token."""
        response = self._request(
            "POST",
            "/api/auth/register",
            json={"username": username, "password": password},
        )
        token = response.json().get("access_token", "")
        self.token = token
        return token

    def me(self) -> Dict[str, Any]:
        """GET /api/auth/me. Returns {id, username}."""
        response = self._request("GET", "/api/auth/me")
        return response.json()

    # Conversation management
    def create_conversation(self) -> Dict[str, Any]:
        """Create a new empty conversation."""
        response = self._request("POST", "/api/conversations")
        return response.json()

    def list_conversations(self) -> List[Dict[str, Any]]:
        """List all conversations, most recent first."""
        response = self._request("GET", "/api/conversations")
        return response.json()

    def get_conversation(self, conversation_id: str) -> Dict[str, Any]:
        """Get a conversation with its full message history."""
        response = self._request("GET", f"/api/conversations/{conversation_id}")
        return response.json()

    def delete_conversation(self, conversation_id: str) -> None:
        """Delete a conversation and all its messages."""
        self._request("DELETE", f"/api/conversations/{conversation_id}")

    def update_conversation_title(
        self, conversation_id: str, title: str
    ) -> Dict[str, Any]:
        """Update the title of a conversation."""
        response = self._request(
            "PATCH",
            f"/api/conversations/{conversation_id}/title",
            json={"title": title},
        )
        return response.json()

    # Phase 7: Conversational AI
    def send(
        self,
        message: str = "",
        files: Optional[List[Dict[str, Any]]] = None,
        conversation_id: str = "",
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Send a message and/or files to the unified chat endpoint.

        Args:
            message: User message text (optional when files are provided)
            files: List of {"bytes": b"...", "name": "file.pdf"} dicts (optional)
            conversation_id: Conversation ID for history lookup
            session_id: Optional session ID for LangGraph thread

        Returns:
            Chat response with formatted text, display format, and data
        """
        data = {
            "message": message,
            "conversation_id": conversation_id,
            "session_id": session_id or "",
        }
        multipart_files = (
            [("files", (f["name"], f["bytes"])) for f in files] if files else None
        )
        response = self._request("POST", "/api/chat", data=data, files=multipart_files)
        return response.json()

    def stream(
        self,
        message: str = "",
        files: Optional[List[Dict[str, Any]]] = None,
        conversation_id: str = "",
        session_id: Optional[str] = None,
    ):
        """
        Send a message and/or files to the streaming chat endpoint.

        Yields parsed SSE event dicts as they arrive from /api/chat/stream.

        Args:
            message: User message text (optional when files are provided)
            files: List of {"bytes": b"...", "name": "file.pdf"} dicts (optional)
            conversation_id: Conversation ID for history lookup
            session_id: Optional session ID for LangGraph thread

        Yields:
            Parsed event dicts with "event" and "data" keys
        """
        import json as _json

        url = f"{self.base_url}/api/chat/stream"
        data = {
            "message": message,
            "conversation_id": conversation_id,
            "session_id": session_id or "",
        }
        multipart_files = (
            [("files", (f["name"], f["bytes"])) for f in files] if files else None
        )
        try:
            with requests.post(
                url,
                data=data,
                files=multipart_files,
                headers=self._auth_headers(),
                stream=True,
                timeout=self.timeout,
            ) as resp:
                resp.raise_for_status()
                for raw in resp.iter_lines():
                    if not raw:
                        continue
                    line = raw.decode("utf-8", errors="replace")
                    if line.startswith("data: "):
                        try:
                            yield _json.loads(line[6:])
                        except _json.JSONDecodeError:
                            continue
        except requests.exceptions.ConnectionError:
            st.error(f"❌ Cannot connect to backend at {self.base_url}")
            st.info(
                "Make sure the FastAPI server is running: `uvicorn backend.main:app --reload`"
            )
        except requests.exceptions.Timeout:
            st.error(f"⏱️ Request timed out after {self.timeout}s")
        except requests.exceptions.HTTPError as e:
            st.error(f"❌ API Error: {e.response.status_code} - {e.response.text}")

    # Cache Management
    @staticmethod
    def clear_cache():
        """
        Clear this session's cached API responses.

        Other open tabs keep their own cache until each entry expires
        (10 s for workflow lists, up to 300 s for contracts).
        """
        st.session_state.pop(_SESSION_CACHE_KEY, None)

    @staticmethod
    def clear_user_data():
        """Drop every cached response and page-level stat this session holds, for logout."""
        APIClient.clear_cache()
        for key in _PAGE_CACHE_KEYS:
            st.session_state.pop(key, None)
