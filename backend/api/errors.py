"""Error text that is safe to send to API clients."""

from voronode_logging.middleware import get_correlation_id


def public_error(message: str) -> str:
    """message plus the request's correlation ID, never the exception itself.

    Exception text can carry hostnames, queries, file paths or credentials,
    so it stays in the logs; the reference lets a user's report be matched
    to the log entry.
    """
    reference = get_correlation_id()
    return f"{message} (reference: {reference})" if reference else message
