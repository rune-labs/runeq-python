"""Clients for Rune's GraphQL API and V2 Stream API.

"""

import urllib.parse
from typing import Dict, Iterator, Union

import requests
from gql import Client as GQLClient
from gql import gql
from gql.transport.exceptions import TransportAlreadyConnected
from gql.transport.requests import RequestsHTTPTransport

from runeq import errors
from runeq.config import BaseConfig, Config
from runeq.http_session import graphql_endpoint

# Error when a client is not initialized
INITIALIZATION_ERROR = errors.InitializationError(
    "runeq must be initialized by calling`initialize` before this function can be used"
)

# Rune GraphQL Client to query stream metadata.
_graph_client = None

# Rune Stream API Client to query stream data.
_stream_client = None

# Rune Strive API Client to query strive data.
_strive_client = None


class _SharedSessionTransport(RequestsHTTPTransport):
    """GraphQL transport that uses the config's shared HTTP session (and its
    timeout and retry policy), instead of creating a new session for every
    query.

    """

    def __init__(self, config: BaseConfig, **kwargs):
        super().__init__(**kwargs)
        self._config = config

    def connect(self):
        if self.session is not None:
            raise TransportAlreadyConnected("Transport is already connected")

        self.session = self._config.http_session
        # gql always passes a timeout (None by default), which would override
        # the session's default timeout
        self.default_timeout = self.session.timeout

    def close(self):
        # Don't close the shared session: other clients are using it.
        self.session = None


class StriveClient:
    """Rune Strive client to query strive data."""

    config: BaseConfig = None

    def __init__(self, config: BaseConfig):
        """Initialize the Strive API Client."""
        self.config = config

    def request(self, method: str, path: str, **kwargs):
        """Makes a request to an endpoint of the Strive API.

        Requests use the config's shared HTTP session. GET, HEAD, PUT and
        DELETE requests are retried on connection errors, timeouts, 429 and
        5xx responses. POST and PATCH requests are only retried if the
        connection fails before the request is sent, so they are never
        applied twice. Rarely, a POST or PATCH that reuses a pooled
        connection the server closed at the same moment fails with
        ``requests.ConnectionError``; retry it yourself if it is safe to
        repeat.

        """
        url = urllib.parse.urljoin(self.config.strive_url, path)
        return self.config.http_session.request(
            method, url, headers=self.config.auth_headers, **kwargs
        )

    def get(self, path: str, **kwargs):
        """Makes get request(s) to an endpoint of the Strive API."""
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs):
        """Makes post request(s) to an endpoint of the Strive API."""
        return self.request("POST", path, **kwargs)

    def patch(self, path: str, **kwargs):
        """Makes patch request(s) to an endpoint of the Strive API."""
        return self.request("PATCH", path, **kwargs)

    def head(self, path: str, **kwargs):
        """Makes head request(s) to an endpoint of the Strive API."""
        return self.request("HEAD", path, **kwargs)


class GraphClient:
    """Rune GraphQL Client to query stream metadata."""

    # Configuration details for the graph client.
    config: BaseConfig = None

    # The GraphQL client.
    _gql_client: GQLClient

    def __init__(self, config: BaseConfig):
        """Initialize the Graph API Client."""
        self.config = config
        self._set_gql_client()

    def _set_gql_client(self):
        """Use the config to create a GQL client"""
        # Timeouts and retries are handled by the config's shared HTTP session
        transport = _SharedSessionTransport(
            self.config,
            url=graphql_endpoint(self.config.graph_url),
            use_json=True,
            headers={"Content-Type": "application/json", **self.config.auth_headers},
        )
        self._gql_client = GQLClient(transport=transport)

    def execute(self, statement: str, **variables) -> Dict:
        """Execute a GraphQL query against the API.

        Requests are retried after connection errors, timeouts, 429 and 5xx
        responses, mutations included, so a mutation may be applied more
        than once and must be safe to repeat.

        """
        for i in range(2):
            try:
                return self._gql_client.execute(
                    gql(statement),
                    variable_values=variables,
                )
            except Exception:
                # The GraphQL client doesn't give us a good way to check
                # specifically for auth errors. After any error, try
                # refreshing auth credentials & repeat the GraphQL request
                if i > 0:
                    raise

                refreshed = self.config.refresh_auth()
                if refreshed:
                    # recreate the gql client, to pick up new headers
                    self._set_gql_client()
                else:
                    raise


class StreamClient:
    """Client to query the V2 Stream API."""

    # Pagination token to get the next page of results.
    HEADER_NEXT_PAGE = "X-Rune-Next-Page-Token"

    # Configuration details for the stream client.
    config: BaseConfig = None

    def __init__(self, config: BaseConfig):
        """Initialize the Stream API Client."""
        self.config = config

    def get(self, path: str, params: dict) -> requests.Response:
        """Make a GET request to the Stream API.

        Args:
            path: The URL path to make the request to.
            params: Query parameters to include in the request.

        Returns:
            The response from the API.

        Raises:
            errors.APIError: On API errors.
        """
        if not path.startswith("/v2"):
            raise ValueError("path must begin with /v2")

        url = urllib.parse.urljoin(self.config.stream_url, path)
        return self._get(url, params)

    def get_data(self, path: str, **params) -> Iterator[Union[str, dict]]:
        """Makes request(s) to an endpoint of the V2 Stream API. Iterates over
        responses, following pagination headers until all data has been
        fetched.

        Args:
            path: Path for an endpoint of the V2 Stream API.
            **params: Query parameters. If the format parameter is "json",
                responses are parsed as JSON. Otherwise, the response is
                returned as text.

        Returns:
            Iterator over the API responses. If the format parameter is "json",
            each value is a dictionary. Otherwise, each value is a
            CSV-formatted string (the default for the V2 API).

        Raises:
            errors.APIError

        """
        if not path.startswith("/v2"):
            raise ValueError("path must begin with /v2")

        url = urllib.parse.urljoin(self.config.stream_url, path)

        # V2 endpoints return CSV-formatted responses by default
        return_json = params.get("format") == "json"

        while True:
            r = self._get(url, params)
            if return_json:
                yield r.json()
            else:
                yield r.text

            if self.HEADER_NEXT_PAGE not in r.headers:
                return

            params["page_token"] = r.headers[self.HEADER_NEXT_PAGE]

    def _get(self, url, params) -> requests.Response:
        """Make a GET request. Raises an exception on API errors.

        Connection errors, 429 and 5xx responses are retried by the config's
        shared HTTP session. On any other 400-range status code, refreshes auth
        tokens and tries the request again (if refresh was successful).
        """
        for i in range(2):
            r = self.config.http_session.get(
                url, headers=self.config.auth_headers, params=params
            )

            if r.ok:
                return r
            elif i < 1 and 400 <= r.status_code < 500 and r.status_code != 429:
                refreshed = self.config.refresh_auth()
                if not refreshed:
                    break
            else:
                break

        # When possible, the API returns details about what went wrong in
        # the json body of the response. Incorporate that detail into the error
        # raised.
        try:
            data = r.json()
        except Exception:
            data = {}

        if "error" in data:
            raise errors.APIError(r.status_code, data["error"])

        r.raise_for_status()


def initialize(*args, **kwargs):
    """Initializes the library with specified configuration options. Sets global
    clients for requests to the GraphQL API and the V2 Stream API.

    Parameters
    ----------
    *args
        Accepts at most 1; a filename. If provided, values will be
        loaded from the file. It is invalid to provide both a filename
        **and** keyword arguments.
    **kwargs
        Initialize client with keyword arguments.
        If using client keys, specify the client_key_id & client_access_key.
        If using access tokens, specify access_token_id & access_token_secret.

    Examples
    --------
    There are several valid ways to use this function:

    >>> initialize()
    # Load the default config file (~/.rune/config)

    >>> initialize('./example_config.yaml')
    # Load values from a YAML file at a specified path

    >>> initialize(access_token_id='foo', access_token_secret='bar')
    >>> initialize(client_key_id='foo', client_access_key='bar')
    # Set configuration values using keyword arguments (instead
    # of a file). This can be used with any valid combination of
    # config options (e.g. with an access token OR a client key).

    """
    config = Config(*args, **kwargs)
    initialize_with_config(config)


def initialize_with_config(config: BaseConfig):
    """Initializes the library using a config object, setting global clients
    for requests to the GraphQL API and the V2 Stream API.

    """
    global _graph_client, _stream_client, _strive_client
    _graph_client = GraphClient(config)
    _stream_client = StreamClient(config)
    _strive_client = StriveClient(config)


def global_graph_client() -> GraphClient:
    """Returns the globally configured GraphQL client. Use
    :class:`~runeq.resources.client.initialize` to configure the client.

    Raises:
        errors.InitializationError: if the library was not initialized.

    """
    if not _graph_client:
        raise INITIALIZATION_ERROR

    return _graph_client


def global_stream_client() -> StreamClient:
    """Returns the globally configured Stream API client. Use
    :class:`~runeq.resources.client.initialize` to configure the client.

    Raises:
        errors.InitializationError: if the library was not initialized.


    """
    if not _stream_client:
        raise INITIALIZATION_ERROR

    return _stream_client


def global_strive_client() -> StriveClient:
    """Returns the globally configured Strive API client. Use
    :class:`~runeq.resources.client.initialize` to configure the client.

    Raises:
        errors.InitializationError: if the library was not initialized.


    """
    if not _strive_client:
        raise INITIALIZATION_ERROR

    return _strive_client
