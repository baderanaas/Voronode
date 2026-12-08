"""Exceptions that mean a dependency cannot be reached, as opposed to a bad request.

Circuit breakers are shared by all users, so they count only outages: an
error one user's request can cause must never block a tool for everyone.
That rules out read timeouts, provider 5xx responses and connections
dropped mid-response, which a large or crafted request can trigger; only
failures to connect at all count (is_outage).

Tools let OUTAGE_ERRORS propagate and turn every other error into a failed
result; the breaker then counts the ones is_outage accepts.
"""

import anthropic
import groq
import httpx
import openai
import requests
from neo4j.exceptions import ServiceUnavailable, SessionExpired
from urllib3.exceptions import ProtocolError


class DependencyUnavailable(ConnectionError):
    """A dependency could not be reached, for clients that report it another way."""


_SDK_CONNECTION_ERRORS = (
    anthropic.APIConnectionError,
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
