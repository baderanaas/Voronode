"""Login and logout state changes for the Streamlit session."""

from .api_client import APIClient

_CONVERSATION_KEYS = (
    "chat_messages",
    "current_conversation_id",
    "conversations",
    "pending_input",
    "session_id",
)


def login(session_state, token: str, username: str) -> None:
    """Start a session for a freshly authenticated user with no leftover data."""
    for key in _CONVERSATION_KEYS:
        session_state.pop(key, None)
    session_state["token"] = token
    session_state["username"] = username
    APIClient.clear_user_data()


def logout(session_state) -> None:
    """End the session: forget the token everywhere and drop cached user data."""
    session_state["token"] = None
    session_state.pop("username", None)
    api = session_state.get("api")
    if api is not None:
        api.token = None
    session_state["chat_messages"] = []
    session_state["current_conversation_id"] = None
    session_state["conversations"] = []
    session_state.pop("pending_input", None)
    session_state.pop("session_id", None)
    APIClient.clear_user_data()
