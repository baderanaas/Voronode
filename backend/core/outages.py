"""Exceptions that mean a dependency cannot be reached, as opposed to a bad request.

Circuit breakers are shared by all users, so they count only outages: an
error one user's request can cause must never block a tool for everyone.
That rules out read timeouts, provider 5xx responses and connections
dropped mid-response, which a large or crafted request can trigger; only
failures to connect at all count (is_outage).

The one exception is the executor's own deadline (ToolTimedOut). A
dependency that accepts connections and then hangs never shows up as a
connect failure, and every call that runs past the deadline leaves a thread
behind that cannot be stopped. Opening the breaker is the only thing that
stops those threads piling up, so the deadline counts even though one
user's repeated slow requests can now block a tool for everyone until a
call succeeds or the cooldown ends.

Tools let OUTAGE_ERRORS propagate and turn every other error into a failed
result; the breaker then counts the ones is_outage accepts.
"""

import groq
import httpx
import openai
import requests
from neo4j.exceptions import ServiceUnavailable, SessionExpired
from urllib3.exceptions import ProtocolError


class DependencyUnavailable(ConnectionError):
    """A dependency could not be reached, for clients that report it another way."""


class ToolTimedOut(DependencyUnavailable):
    """A tool ran past the executor's deadline; the breaker counts it as an outage."""


_SDK_CONNECTION_ERRORS = (
    openai.APIConnectionError,
    groq.APIConnectionError,
)

_CONNECT_FAILURES = (httpx.ConnectError, httpx.ConnectTimeout)

OUTAGE_ERRORS = (
    ConnectionError,
    ServiceUnavailable,
    SessionExpired,
    requests.ConnectionError,
    *_CONNECT_FAILURES,
    *_SDK_CONNECTION_ERRORS,
)
"""Everything that may be an outage; tools let these reach the breaker."""


def is_outage(exc: BaseException) -> bool:
    """True only if exc shows the dependency could not be connected to at all."""
    if isinstance(exc, _SDK_CONNECTION_ERRORS):
        return isinstance(exc.__cause__, _CONNECT_FAILURES)
    if isinstance(exc, requests.ConnectionError):
        reason = exc.args[0] if exc.args else None
        return not isinstance(reason, ProtocolError)
    if isinstance(exc, (ServiceUnavailable, SessionExpired, *_CONNECT_FAILURES)):
        return True
    return isinstance(exc, (ConnectionRefusedError, DependencyUnavailable))
