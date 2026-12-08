"""Throttle repeated failed logins so passwords cannot be guessed at speed.

Failures are counted per username over a sliding window. Once a username
reaches the limit, its logins are refused until the oldest failure leaves
the window; a successful login clears its count. Anyone can therefore lock
an account for one window by failing its logins, the usual cost of a
per-account limit.

There is no per-IP limit: the API is reachable only through the frontend
container, so every request arrives from the same address and an IP limit
would lock every login at once.

State lives in process memory: each API replica keeps its own counts, and a
restart clears them. Past MAX_TRACKED_USERNAMES, the username whose last
failure is oldest is forgotten first, but a locked username is never
forgotten: otherwise failing logins for many other names would unlock it.
Locked usernames take no new failures, so they can only grow the table as
fast as an attacker can lock new ones.
"""

import threading
import time
from collections import OrderedDict, deque
from typing import Callable, Deque

from backend.core.config import settings

MAX_TRACKED_USERNAMES = 10_000


class LoginThrottle:
    """Sliding-window count of failed logins per key."""

    def __init__(
        self,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = MAX_TRACKED_USERNAMES,
    ):
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._clock = clock
        self._failures: "OrderedDict[str, Deque[float]]" = OrderedDict()
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> int:
        """How many of key's failures are inside the window; drops the rest."""
        failures = self._failures.get(key)
        if failures is None:
            return 0
        while failures and now - failures[0] >= self.window_seconds:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return 0
        return len(failures)

    def retry_after(self, key: str, limit: int) -> float:
        """Seconds until key may try again; 0 if it may try now."""
        with self._lock:
            now = self._clock()
            if self._recent(key, now) < limit:
                return 0.0
            return self.window_seconds - (now - self._failures[key][0])

    def record_failure(self, key: str, limit: int) -> None:
        """Count one failed attempt against key; limit is the lockout threshold."""
        with self._lock:
            now = self._clock()
            self._failures.setdefault(key, deque()).append(now)
            self._failures.move_to_end(key)
            for oldest in list(self._failures):
                if len(self._failures) <= self.max_keys:
                    break
                if oldest != key and self._recent(oldest, now) < limit:
                    self._failures.pop(oldest, None)

    def reset(self, key: str) -> None:
        """Forget key's failures."""
        with self._lock:
            self._failures.pop(key, None)


login_throttle = LoginThrottle(window_seconds=settings.login_failure_window_seconds)


def login_key(username: str) -> str:
    """The throttle key for a username; case and surrounding spaces do not matter."""
    return f"user:{username.strip().lower()}"
