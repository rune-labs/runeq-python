"""
Shared HTTP session used by all Rune API clients.

A single :class:`RuneHTTPSession` is created per config (see
:attr:`runeq.config.BaseConfig.http_session`), so the GraphQL, Stream and
Strive clients reuse connections and share the same timeout and retry policy.

"""

from collections.abc import Collection
from enum import Enum

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import MaxRetryError, ResponseError
from urllib3.util.retry import Retry

Timeout = float | tuple[float, float]

DEFAULT_TIMEOUT: Timeout = (10, 70)
"""
Default timeout (in seconds) applied to every request, as a
(connect timeout, read timeout) tuple. Rune's load balancers end requests
after 60 seconds, so the read timeout is set just above that: a slow request
gets the load balancer's 504 (which is retried) rather than a client timeout.

"""

DEFAULT_MAX_RETRIES = 3
"""
Default number of times a failed request is retried.

"""

DEFAULT_BACKOFF_FACTOR = 1.0
"""
Default exponential backoff factor (in seconds) between retries. Retries sleep
for ``backoff_factor * 2 ** (retry_number - 1)`` seconds (the first retry is
immediate), unless the server sends a ``Retry-After`` header.

"""

RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
"""
HTTP status codes that trigger a retry.

"""

MAX_RETRY_AFTER = 60
"""
Longest ``Retry-After`` delay (in seconds) the client will wait for. If the
server asks for a longer wait, the request is not retried and the response is
returned as is.

"""


class _Unset(Enum):
    """Marks a keyword argument that wasn't passed (None is a meaningful
    value)."""

    UNSET = "UNSET"


_UNSET = _Unset.UNSET


def graphql_endpoint(graph_url: str) -> str:
    """URL of the GraphQL endpoint for a GraphQL API base URL."""
    return f"{graph_url.rstrip('/')}/graphql"


class _Retry(Retry):
    """Retry policy that gives up instead of waiting for a long
    ``Retry-After``.

    """

    def increment(self, method=None, url=None, response=None, *args, **kwargs):
        if response is not None and self.respect_retry_after_header:
            retry_after = self.get_retry_after(response)
            if retry_after is not None and retry_after > MAX_RETRY_AFTER:
                # With raise_on_status=False, urllib3 returns the response
                raise MaxRetryError(
                    kwargs.get("_pool"),  # pyright: ignore[reportArgumentType]
                    url,
                    ResponseError(f"Retry-After of {retry_after}s is too long"),
                )

        return super().increment(method, url, response, *args, **kwargs)


def _build_retry(
    max_retries: int,
    backoff_factor: float,
    allowed_methods: Collection[str] | None,
) -> Retry:
    """Build the urllib3 retry policy.

    Connection errors are retried for every method (the request was never
    sent). Read errors and retryable status codes are retried only for
    ``allowed_methods`` (None means all methods).

    """
    return _Retry(
        total=max_retries,
        connect=max_retries,
        read=max_retries,
        status=max_retries,
        other=0,
        backoff_factor=backoff_factor,
        status_forcelist=RETRY_STATUS_CODES,
        allowed_methods=allowed_methods,
        respect_retry_after_header=True,
        # Return the final response instead of raising, so callers can surface
        # the API's error details.
        raise_on_status=False,
    )


class RuneHTTPSession(requests.Session):
    """A :class:`requests.Session` that applies a default timeout to every
    request.

    """

    def __init__(self, timeout: Timeout | None = DEFAULT_TIMEOUT):
        super().__init__()
        self.timeout = timeout

    # requests' signature has 16 parameters; we only intercept timeout
    def request(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, method, url, timeout: Timeout | None | _Unset = _UNSET, **kwargs
    ):
        """Send a request, using the default timeout if none is provided.
        Pass ``timeout=None`` to disable the timeout for this request.

        """
        if timeout is _UNSET:
            timeout = self.timeout

        return super().request(method, url, timeout=timeout, **kwargs)


def build_http_session(
    timeout: Timeout | None = DEFAULT_TIMEOUT,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
    graph_url: str | None = None,
) -> RuneHTTPSession:
    """Create an HTTP session with a default timeout and retry policy.

    Retries use exponential backoff on connection errors, read errors and
    status codes in :data:`RETRY_STATUS_CODES`, honoring ``Retry-After`` (up
    to :data:`MAX_RETRY_AFTER`). Only idempotent methods are retried after the
    request was sent, except for the GraphQL endpoint under ``graph_url``:
    GraphQL queries are sent as POST requests, so all methods are retried
    there.

    That includes GraphQL mutations: a 5xx or read timeout doesn't mean the
    server skipped the mutation, so a retry can apply it twice. Any mutation
    sent through the GraphClient must be safe to repeat.

    Args:
        timeout: Default timeout for requests, in seconds. Either a single
            number or a (connect, read) tuple. None disables the timeout.
        max_retries: Maximum number of retries per request. 0 disables
            retries.
        backoff_factor: Exponential backoff factor, in seconds.
        graph_url: Base URL of the GraphQL API.

    """
    session = RuneHTTPSession(timeout=timeout)

    adapter = HTTPAdapter(
        max_retries=_build_retry(
            max_retries, backoff_factor, allowed_methods=Retry.DEFAULT_ALLOWED_METHODS
        )
    )
    for prefix in ("http://", "https://"):
        session.mount(prefix, adapter)

    if graph_url:
        # requests picks the adapter with the longest matching prefix
        graph_adapter = HTTPAdapter(
            max_retries=_build_retry(max_retries, backoff_factor, allowed_methods=None)
        )
        session.mount(graphql_endpoint(graph_url), graph_adapter)

    return session
