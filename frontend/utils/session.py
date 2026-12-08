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
    """End the session: forget the token everywhere and drop cached user data.

    Every session key is removed, including per-page and per-workflow state
    (notes typed in review forms, expanded rows), so the next user of the
    browser starts from nothing. Only the API client object is kept, with
    its token cleared.
    """
    api = session_state.get("api")
    if api is not None:
        api.token = None
    for key in list(session_state.keys()):
        if key != "api":
            del session_state[key]
    session_state["token"] = None
    session_state["chat_messages"] = []
    session_state["current_conversation_id"] = None
    session_state["conversations"] = []
    APIClient.clear_user_data()
