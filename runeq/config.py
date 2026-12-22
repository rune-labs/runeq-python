"""
Configuration for accessing Rune APIs.

"""

import math
import os
from logging import getLogger

import boto3
import yaml

from runeq.http_session import (
    _UNSET,
    DEFAULT_BACKOFF_FACTOR,
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    RuneHTTPSession,
    build_http_session,
)

log = getLogger(__name__)


AUTH_METHOD_CLIENT_KEYS = "client_keys"
"""
Auth method to use a Client Key pair for authentication.

"""

AUTH_METHOD_JWT = "jwt"
"""
Auth method to use a JWT for authentication.

"""

AUTH_METHOD_COGNITO_REFRESH = "cognito_refresh"
"""
Auth method to use a Cognito refresh token for authentication.

"""

AUTH_METHOD_ACCESS_TOKEN = "access_token"
"""
Auth method to use a user access token for authentication.

"""

AUTH_METHOD_CUSTOM = "custom"
"""
Auth method to use custom authentication headers.

"""

DEFAULT_CONFIG_YAML = "~/.rune/config"
"""
Default path for the config file (yaml formatted)

"""


def _load_string(name, value):
    """
    Parse a string config value as YAML, so values written by
    ``runeq configure set`` (which stores every value as a string) behave
    like the same value typed into the config file: "null" is None,
    "[10, 70]" is a list and "30" is a number.

    """
    if not isinstance(value, str):
        return value

    if not value.strip():
        raise ValueError(f"{name} must not be empty")

    try:
        return yaml.safe_load(value)
    except yaml.YAMLError:
        raise ValueError(f"{name} is not a valid value: {value!r}") from None


def _parse_number(name, value, minimum=0, allow_minimum=True, integer=False):
    """
    Parse a numeric config value, which may be a string (see _load_string).

    """
    value = _load_string(name, value)
    if isinstance(value, str) and not integer:
        # YAML only reads floats with a decimal point (e.g. not "1e3")
        try:
            value = float(value)
        except ValueError:
            pass

    valid_type = (int,) if integer else (int, float)
    if isinstance(value, bool) or not isinstance(value, valid_type):
        kind = "an integer" if integer else "a number"
        raise ValueError(f"{name} must be {kind}, got {value!r}")

    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value!r}")

    if value < minimum or (value == minimum and not allow_minimum):
        bound = ">=" if allow_minimum else ">"
        raise ValueError(f"{name} must be {bound} {minimum}, got {value!r}")

    return value


def _parse_timeout(value):
    """
    Parse a timeout config value: None, a positive number, or a
    (connect, read) pair of positive numbers. Strings are parsed as YAML
    (see _load_string).

    """
    value = _load_string("timeout", value)
    if value is None:
        return None

    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            raise ValueError(
                f"timeout must be a number or a [connect, read] pair, got {value!r}"
            )
        return tuple(_parse_number("timeout", v, allow_minimum=False) for v in value)

    return _parse_number("timeout", value, allow_minimum=False)


class BaseConfig:
    """Base class to hold configuration for accessing Rune APIs."""

    graph_url: str
    stream_url: str
    strive_url: str

    # Default timeout (in seconds) for HTTP requests: a single number or a
    # (connect, read) tuple. None disables the timeout.
    timeout = DEFAULT_TIMEOUT

    # Maximum number of retries for failed HTTP requests.
    max_retries = DEFAULT_MAX_RETRIES

    # Exponential backoff factor (in seconds) between retries.
    backoff_factor = DEFAULT_BACKOFF_FACTOR

    _http_session = None
    _http_session_pid = None

    @property
    def http_session(self) -> RuneHTTPSession:
        """
        HTTP session shared by all API clients that use this config.

        The session is created on first access, using the config's timeout
        and retry settings. A forked child process gets its own session.

        """
        if self._http_session is None or self._http_session_pid != os.getpid():
            # A forked child must not reuse (or close) the parent's pooled
            # connections: both processes would share the same sockets.
            self._http_session_pid = os.getpid()
            self._http_session = build_http_session(
                timeout=self.timeout,
                max_retries=self.max_retries,
                backoff_factor=self.backoff_factor,
                graph_url=getattr(self, "graph_url", None),
            )

        return self._http_session

    def reset_http_session(self):
        """
        Close the shared HTTP session. A new session is created (using the
        current settings) the next time it is accessed.

        """
        if self._http_session is not None:
            # only close a session this process created (see http_session)
            if self._http_session_pid == os.getpid():
                self._http_session.close()
            self._http_session = None

    def refresh_auth(self) -> bool:
        """
        Refresh authentication credentials if possible, returning a bool
        indicating if the refresh occurred.

        This is specific to the authentication style: e.g. it may
        be implemented to refresh a JWT. By default, it is a no-op.

        The API clients contain logic to catch possible authentication
        errors, invoke this method, and retry the request (if credentials
        are successfully refreshed).

        """
        return False

    @property
    def auth_headers(self) -> dict:
        """
        Authentication headers for HTTP requests to Rune APIs.

        """
        raise NotImplementedError("auth_headers must be implemented by a subclass")


class Config(BaseConfig):
    """
    Holds configuration for Rune API usage (e.g. auth credentials, URLs, etc)

    """

    def __init__(self, *args: str, **kwargs):
        """
        Initialize configuration options.

        Args:
            *args: Accepts at most 1; a filename. If provided, values will be
                loaded from the file, using `load_yaml()`. It is invalid to
                provide both a filename **and** keyword arguments.
            **kwargs: Passed to set_values().

        Examples:
            There are three valid ways to create a config:

            >>> cfg = Config()
            # Load from default file location (~/.rune/config)

            >>> cfg = Config('./example_config.yaml')
            # Load from a specified YAML file

            >>> cfg = Config(access_token_id='foo', access_token_secret='bar')
            # Set values using keyword arguments. This can be used with any
            # valid combination of config options; the example above sets a
            # user access token.

        """
        self.graph_url = "https://graph.runelabs.io"
        self.stream_url = "https://stream.runelabs.io"
        self.strive_url = "https://strivepd.runelabs.io"
        self.auth_method = None

        self._access_token_id = None
        self._access_token_secret = None
        self._client_access_key = None
        self._client_key_id = None
        self._jwt = None
        self._cognito_client_id = None
        self._cognito_refresh_token = None
        self._custom_auth_headers = None

        if args and kwargs:
            raise TypeError(
                "__init__() cannot accept both positional arguments and "
                "keyword arguments"
            )
        elif args:
            if len(args) > 1:
                raise TypeError(
                    "__init__() takes at most 1 positional argument but "
                    f"{len(args)} were given"
                )

            self.load_yaml(*args)
        elif not kwargs:
            self.load_yaml()
        else:
            self.set_values(**kwargs)

    def load_yaml(self, filename=DEFAULT_CONFIG_YAML):
        """
        Set values from a YAML file. Keys from the file are passed directly to
        set_values(), as kwargs.

        Args:
            filename: File path for a YAML-formatted config file

        """
        with open(os.path.expanduser(filename)) as f:
            params = yaml.safe_load(f)
        return self.set_values(**params)

    def set_values(
        self,
        auth_method=None,
        access_token_id=None,
        access_token_secret=None,
        client_key_id=None,
        client_access_key=None,
        jwt=None,
        cognito_client_id=None,
        cognito_refresh_token=None,
        cognito_region_name="us-west-2",
        stream_url=None,
        graph_url=None,
        strive_url=None,
        custom_auth_headers=None,
        timeout=_UNSET,
        max_retries=None,
        backoff_factor=None,
        **kwargs,
    ):
        """
        Set configuration values.

        Args:
            auth_method: What type of authentication credentials to use. Must
                be one of 'access_token', 'client_keys', or 'jwt'. If not set,
                the auth method is inferred based on which credentials are
                specified (as long as it's unambiguous).
            access_token_id: User access token ID
            access_token_secret: User access token secret
            client_key_id: Client key ID
            client_access_key: Client access key
            jwt: JWT
            stream_url: base URL to use for the stream API
            graph_url: base URL to use for the graph API
            strive_url: base URL to use for the strive API
            custom_auth_headers: custom authentication headers to use for the request
            timeout: default timeout for HTTP requests, in seconds. Either a
                number or a [connect, read] pair. None (``null`` in YAML)
                disables the timeout.
            max_retries: maximum number of retries for failed HTTP requests
                (connection errors, 429 and 5xx responses).
            backoff_factor: exponential backoff factor (in seconds) between
                retries.
            **kwargs: Arbitrary values may be provided, but they are ignored.

        """
        if stream_url is not None:
            self.stream_url = stream_url

        if graph_url is not None:
            self.graph_url = graph_url

        if strive_url is not None:
            self.strive_url = strive_url

        if timeout is not _UNSET:
            self.timeout = _parse_timeout(timeout)

        if max_retries is not None:
            self.max_retries = _parse_number("max_retries", max_retries, integer=True)

        if backoff_factor is not None:
            self.backoff_factor = _parse_number("backoff_factor", backoff_factor)

        # pick up any changes to URLs, timeouts or retries
        self.reset_http_session()

        if auth_method is None:
            num_auth_methods_set = sum(
                [
                    bool(access_token_id or access_token_secret),
                    bool(client_access_key or client_key_id),
                    bool(jwt),
                    bool(cognito_refresh_token and cognito_client_id),
                    bool(custom_auth_headers),
                ]
            )

            if num_auth_methods_set > 1:
                raise ValueError(
                    "Cannot infer auth method: multiple credentials were "
                    "provided. Specify auth_method kwarg to disambiguate."
                )
            elif access_token_id and access_token_secret:
                auth_method = AUTH_METHOD_ACCESS_TOKEN
            elif client_key_id and client_access_key:
                auth_method = AUTH_METHOD_CLIENT_KEYS
            elif jwt:
                auth_method = AUTH_METHOD_JWT
            elif cognito_refresh_token and cognito_client_id:
                auth_method = AUTH_METHOD_COGNITO_REFRESH
            elif custom_auth_headers:
                auth_method = AUTH_METHOD_CUSTOM
            else:
                raise ValueError(
                    "Cannot infer auth method: a complete set of credentials "
                    "was not provided."
                )

        self.auth_method = auth_method

        if access_token_id is not None:
            self._access_token_id = access_token_id

        if access_token_secret is not None:
            self._access_token_secret = access_token_secret

        if client_key_id is not None:
            self._client_key_id = client_key_id

        if client_access_key is not None:
            self._client_access_key = client_access_key

        if jwt is not None:
            self._jwt = jwt

        if cognito_client_id is not None:
            self._cognito_client_id = cognito_client_id

        if cognito_refresh_token is not None:
            self._cognito_refresh_token = cognito_refresh_token

        if custom_auth_headers is not None:
            self._custom_auth_headers = custom_auth_headers

        self._cognito_client = boto3.client(
            "cognito-idp",
            region_name=cognito_region_name,
        )

        # access auth headers to ensure they're valid
        _ = self.auth_headers

    @property
    def client_auth_headers(self):
        """
        Authentication headers for HTTP requests, using client key pair.

        """
        if not self._client_access_key:
            raise ValueError("Client access key is not set")
        if not self._client_key_id:
            raise ValueError("Client key id is not set")

        return {
            "X-Rune-Client-Key-ID": self._client_key_id,
            "X-Rune-Client-Access-Key": self._client_access_key,
        }

    @property
    def jwt_auth_headers(self):
        """
        Authentication headers for HTTP requests, using a JWT.

        """
        if not self._jwt:
            if not self.refresh_auth():
                raise ValueError("JWT is not set")

        return {
            "X-Rune-User-Access-Token": self._jwt,
        }

    def refresh_auth(self) -> bool:
        """
        Use the refresh token to get a new JWT.

        Returns:
             Bool indicating if JWT was refreshed.

        Raises:
            Exception if the refresh token request fails

        """
        if not self._cognito_refresh_token:
            return False

        log.debug("refreshing cognito JWT")
        response = self._cognito_client.initiate_auth(
            AuthFlow="REFRESH_TOKEN_AUTH",
            AuthParameters={
                "REFRESH_TOKEN": self._cognito_refresh_token,
            },
            ClientId=self._cognito_client_id,
        )
        self._jwt = response["AuthenticationResult"]["AccessToken"]
        return True

    @property
    def access_token_auth_headers(self):
        """
        Authentication headers for HTTP requests, using a User access token.

        """
        if not self._access_token_id:
            raise ValueError("Access token id is not set")

        if not self._access_token_secret:
            raise ValueError("Access token secret is not set")

        return {
            "X-Rune-User-Access-Token-Id": self._access_token_id,
            "X-Rune-User-Access-Token-Secret": self._access_token_secret,
        }

    @property
    def custom_auth_headers(self):
        """
        Authentication headers for HTTP requests, using custom authentication headers.
        """
        if not self._custom_auth_headers:
            raise ValueError("Custom authentication headers are not set")

        return self._custom_auth_headers

    @property
    def auth_headers(self):
        """
        Authentication headers for HTTP requests to Rune APIs.

        """
        if self.auth_method == AUTH_METHOD_ACCESS_TOKEN:
            return self.access_token_auth_headers
        elif self.auth_method == AUTH_METHOD_CLIENT_KEYS:
            return self.client_auth_headers
        elif self.auth_method == AUTH_METHOD_JWT:
            return self.jwt_auth_headers
        elif self.auth_method == AUTH_METHOD_COGNITO_REFRESH:
            return self.jwt_auth_headers
        elif self.auth_method == AUTH_METHOD_CUSTOM:
            return self.custom_auth_headers
        else:
            raise ValueError(
                f'Invalid auth_method "{self.auth_method}": expected one of '
                f"({AUTH_METHOD_ACCESS_TOKEN}, "
                f"{AUTH_METHOD_CLIENT_KEYS}, "
                f"{AUTH_METHOD_JWT}, "
                f"{AUTH_METHOD_COGNITO_REFRESH}, "
                f"{AUTH_METHOD_CUSTOM})"
            )
