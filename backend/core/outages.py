"""Exceptions that mean a dependency is down, as opposed to a bad request.

Circuit breakers are shared by all users, so they count only these: an
error caused by one user's input must never block a tool for everyone.
Tools let these propagate and turn every other error into a failed result.
"""

import anthropic
import groq
import httpx
import openai
import requests
from neo4j.exceptions import ServiceUnavailable, SessionExpired


class DependencyUnavailable(ConnectionError):
    """A dependency could not be reached, for clients that report it another way."""


OUTAGE_ERRORS = (
    ConnectionError,
    TimeoutError,
    ServiceUnavailable,
    SessionExpired,
    httpx.TransportError,
    requests.ConnectionError,
    requests.Timeout,
    anthropic.APIConnectionError,
    anthropic.InternalServerError,
    openai.APIConnectionError,
    openai.InternalServerError,
    groq.APIConnectionError,
    groq.InternalServerError,
)
