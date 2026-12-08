"""Repeated failed logins are refused with 429 instead of checked forever."""

from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routers import auth
from backend.auth.rate_limit import LoginThrottle
from backend.core.config import settings
from backend.auth.utils import hash_password

PASSWORD = "correct-horse-battery"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def api(clock, monkeypatch):
    monkeypatch.setattr(auth, "login_throttle", LoginThrottle(window_seconds=900, clock=clock))
    monkeypatch.setattr(settings, "login_max_failures_per_user", 5)
    store = Mock()
    store.get_by_username.side_effect = lambda name: (
        {"id": "u1", "username": "alice", "hashed_pw": hash_password(PASSWORD)} if name == "alice" else None
    )
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    with patch.object(auth, "UserStore", return_value=store):
        yield TestClient(app), store


def _login(client, password, username="alice"):
    return client.post("/api/auth/login", data={"username": username, "password": password})


def test_five_failures_lock_the_username(api):
    client, store = api

    codes = [_login(client, "wrong").status_code for _ in range(5)]
    locked = _login(client, PASSWORD)

    assert codes == [401] * 5
    assert locked.status_code == 429
    assert int(locked.headers["Retry-After"]) > 0
    assert store.get_by_username.call_count == 5


def test_lock_lifts_after_the_window(api, clock):
    client, _ = api
    for _ in range(5):
        _login(client, "wrong")

    clock.now += 901

    assert _login(client, PASSWORD).status_code == 200


def test_success_clears_the_username_count(api):
    client, _ = api
    for _ in range(4):
        _login(client, "wrong")

    assert _login(client, PASSWORD).status_code == 200
    assert [_login(client, "wrong").status_code for _ in range(4)] == [401] * 4
    assert _login(client, PASSWORD).status_code == 200


def test_username_case_does_not_reset_the_count(api):
    client, _ = api
    for name in ("alice", "ALICE", "Alice ", "aLiCe", "alice"):
        _login(client, "wrong", username=name)

    assert _login(client, PASSWORD).status_code == 429


def test_failures_on_other_usernames_never_lock_this_one(api):
    """Every request comes through the frontend, so nothing is counted per address."""
    client, _ = api
    for i in range(50):
        _login(client, "wrong", username=f"user{i}")

    assert _login(client, PASSWORD).status_code == 200


def test_tracked_usernames_are_bounded(clock):
    throttle = LoginThrottle(window_seconds=900, clock=clock, max_keys=3)
    for name in ("a", "b", "c", "d"):
        throttle.record_failure(name, limit=5)

    assert list(throttle._failures) == ["b", "c", "d"]


def test_locked_username_is_not_evicted_by_a_flood_of_others(clock):
    throttle = LoginThrottle(window_seconds=900, clock=clock, max_keys=3)
    for _ in range(5):
        throttle.record_failure("victim", limit=5)

    for i in range(10):
        throttle.record_failure(f"noise{i}", limit=5)

    assert throttle.retry_after("victim", 5) > 0
    assert len(throttle._failures) == 3


def test_overlong_password_fails_login_like_any_wrong_password(api):
    client, _ = api

    response = _login(client, "x" * 100)

    assert response.status_code == 401


def test_overlong_password_is_refused_at_registration(api):
    client, store = api

    response = client.post(
        "/api/auth/register", json={"username": "bob", "password": "é" * 40}
    )

    assert response.status_code == 422
    assert "72 bytes" in response.json()["detail"]
    store.create_user.assert_not_called()


def test_unknown_username_still_runs_a_password_check(api):
    client, _ = api

    with patch.object(auth, "burn_password_check") as burn:
        response = _login(client, "whatever", username="nobody")
        _login(client, "wrong")

    assert response.status_code == 401
    burn.assert_called_once_with("whatever")

