"""Periodic page refresh that never blocks the page from rendering."""

import time

import streamlit as st


def auto_refresh(seconds: int, key: str) -> None:
    """Rerun the whole page every *seconds* without sleeping in the script.

    A timed fragment ticks in the background; the page itself renders
    immediately and stays responsive between refreshes. *key* names the
    session-state slot that remembers when this page last refreshed.
    """

    @st.fragment(run_every=seconds)
    def _tick() -> None:
        now = time.monotonic()
        last = st.session_state.get(key)
        if last is None:
            st.session_state[key] = now
        elif now - last >= seconds - 0.5:
            st.session_state[key] = now
            st.rerun(scope="app")

    _tick()
