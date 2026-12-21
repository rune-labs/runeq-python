"""
Tests for the shared HTTP session: timeouts and retries.

These run against a local HTTP server that replays scripted responses, so the
real urllib3 retry logic is exercised.

"""

import json
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from unittest import TestCase, mock

import requests
import urllib3
from requests.adapters import HTTPAdapter

from runeq import errors
from runeq.config import BaseConfig, Config
from runeq.http_session import (
    DEFAULT_BACKOFF_FACTOR,
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    RuneHTTPSession,
    build_http_session,
)
from runeq.resources.client import (
    GraphClient,
    StreamClient,
    StriveClient,
    _SharedSessionTransport,
)
from runeq.resources.sleep import get_sleep_metrics


class _ScriptedServer(ThreadingHTTPServer):
    """HTTP server that records requests and replays scripted responses."""

    daemon_threads = True

    def __init__(self):
        """Listen on a free local port."""
        super().__init__(("127.0.0.1", 0), _ScriptedHandler)
        self.lock = threading.Lock()
        self.responses: list[dict[str, Any]] = []
        self.requests = []


class _ScriptedHandler(BaseHTTPRequestHandler):
    """Replies with the next scripted response from the server's queue.

    Each scripted response is a dict with keys: status (int), body (str or
    dict), headers (dict), delay (seconds to sleep before replying).

    """

    def _handle(self):
        """Record the request and send the next scripted response."""
        server = cast(_ScriptedServer, self.server)
        with server.lock:
            server.requests.append((self.command, self.path))
            spec: dict[str, Any] = (
                server.responses.pop(0) if server.responses else {"status": 200}
            )

        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)

        if spec.get("delay"):
            time.sleep(spec["delay"])

        body = spec.get("body", "")
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
        body = body.encode()

        try:
            self.send_response(spec.get("status", 200))
            for key, value in spec.get("headers", {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # the client gave up (e.g. it timed out)
            pass

    do_GET = do_POST = do_PATCH = do_HEAD = _handle

    def log_message(self, format, *args):
        """Keep test output quiet."""
        pass


class _ServerTestCase(TestCase):
    """Starts a local scripted HTTP server for each test."""

    def setUp(self):
        """Start the server in a background thread."""
        self.server = _ScriptedServer()
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        """Stop the server."""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def reset(self):
        """Forget scripted responses and recorded requests."""
        self.server.responses.clear()
        self.server.requests.clear()

    def script(self, *responses):
        """Queue responses for the server to send, in order."""
        self.server.responses.extend(responses)

    @property
    def request_count(self):
        """Number of requests the server has received."""
        return len(self.server.requests)

    def make_config(self, **kwargs):
        """Config pointing all APIs at the local server, with no backoff."""
        kwargs.setdefault("backoff_factor", 0)
        kwargs.setdefault("graph_url", self.base_url)
        kwargs.setdefault("stream_url", self.base_url)
        kwargs.setdefault("strive_url", self.base_url)
        return Config(client_key_id="key", client_access_key="secret", **kwargs)


class TestSharedSession(TestCase):
    """The HTTP session is created once per config and shared by clients."""

    def test_clients_share_one_session(self):
        """The GraphQL transport borrows the config's session and leaves it
        open, since gql closes the transport after every query."""
        config = Config(client_key_id="key", client_access_key="secret")
        session = config.http_session
        transport = GraphClient(config)._gql_client.transport

        assert isinstance(transport, _SharedSessionTransport)
        transport.connect()
        self.assertIs(transport.session, session)

        transport.close()
        self.assertIs(config.http_session, session)

    def test_separate_configs_get_separate_sessions(self):
        """Each config has its own session (and settings)."""
        config1 = Config(client_key_id="key", client_access_key="secret")
        config2 = Config(client_key_id="key", client_access_key="secret")

        self.assertIsNot(config1.http_session, config2.http_session)

    def test_set_values_resets_session(self):
        """Changing settings replaces the session so they take effect."""
        config = Config(client_key_id="key", client_access_key="secret")
        session = config.http_session

        config.set_values(
            client_key_id="key", client_access_key="secret", max_retries=1
        )

        self.assertIsNot(config.http_session, session)

    def test_settings(self):
        """Timeout and retry settings come from the config."""
        cases = [
            ({}, DEFAULT_TIMEOUT, DEFAULT_MAX_RETRIES, DEFAULT_BACKOFF_FACTOR),
            (
                {"timeout": [1, 2], "max_retries": 5, "backoff_factor": 0.5},
                (1, 2),
                5,
                0.5,
            ),
            ({"timeout": None}, None, DEFAULT_MAX_RETRIES, DEFAULT_BACKOFF_FACTOR),
            # `runeq configure set` writes every value as a string
            (
                {"timeout": "30", "max_retries": "5", "backoff_factor": "0.5"},
                30,
                5,
                0.5,
            ),
            ({"timeout": "null"}, None, DEFAULT_MAX_RETRIES, DEFAULT_BACKOFF_FACTOR),
            (
                {"timeout": "[10, 70]"},
                (10, 70),
                DEFAULT_MAX_RETRIES,
                DEFAULT_BACKOFF_FACTOR,
            ),
            ({"timeout": "1e3"}, 1000.0, DEFAULT_MAX_RETRIES, DEFAULT_BACKOFF_FACTOR),
            ({"max_retries": 0}, DEFAULT_TIMEOUT, 0, DEFAULT_BACKOFF_FACTOR),
        ]
        for kwargs, timeout, max_retries, backoff_factor in cases:
            with self.subTest(kwargs=kwargs):
                config = Config(
                    client_key_id="key", client_access_key="secret", **kwargs
                )
                session = config.http_session
                adapter = session.get_adapter("https://example.com")
                assert isinstance(adapter, HTTPAdapter)
                retry = adapter.max_retries

                self.assertEqual(session.timeout, timeout)
                self.assertEqual(retry.total, max_retries)
                self.assertEqual(retry.backoff_factor, backoff_factor)

    def test_invalid_settings(self):
        """Invalid timeout and retry settings fail when the config is
        created, not on the first request."""
        cases = [
            {"timeout": 0},
            {"timeout": -1},
            {"timeout": "soon"},
            {"timeout": [1, 2, 3]},
            {"timeout": [1, 0]},
            {"timeout": True},
            {"timeout": ""},
            {"timeout": "nan"},
            {"timeout": "inf"},
            {"timeout": float("inf")},
            {"timeout": "[10, 70"},
            {"timeout": "[10, nan]"},
            {"max_retries": -1},
            {"max_retries": 1.5},
            {"max_retries": "three"},
            {"backoff_factor": -0.5},
            {"backoff_factor": "slow"},
            {"backoff_factor": "nan"},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    Config(client_key_id="key", client_access_key="secret", **kwargs)

    def test_forked_process_gets_new_session(self):
        """A forked child must not reuse or close the parent's pooled
        connections."""
        config = Config(client_key_id="key", client_access_key="secret")
        parent_session = config.http_session

        with mock.patch.object(parent_session, "close") as mock_close:
            with mock.patch("runeq.config.os.getpid", return_value=-1):
                child_session = config.http_session
                self.assertIs(config.http_session, child_session)

                config.reset_http_session()

        self.assertIsNot(child_session, parent_session)
        mock_close.assert_not_called()

    def test_base_config_subclass(self):
        """Custom BaseConfig subclasses get a session with default settings."""

        class CustomConfig(BaseConfig):
            graph_url = "https://graph.example.com"
            stream_url = "https://stream.example.com"
            strive_url = "https://strive.example.com"

            @property
            def auth_headers(self):
                return {}

        config = CustomConfig()
        self.assertIs(config.http_session, config.http_session)
        self.assertEqual(config.http_session.timeout, DEFAULT_TIMEOUT)


class TestTimeoutArgument(TestCase):
    """Every request gets the default timeout unless it passes its own."""

    def test_request_timeout(self):
        """An explicit timeout wins; an explicit None disables it."""
        cases = [
            ({}, (1, 2)),
            ({"timeout": 5}, 5),
            ({"timeout": None}, None),
        ]
        session = RuneHTTPSession(timeout=(1, 2))
        for kwargs, expected in cases:
            with self.subTest(kwargs=kwargs):
                with mock.patch("requests.Session.send") as mock_send:
                    session.get("https://example.com", **kwargs)

                self.assertEqual(mock_send.call_args.kwargs["timeout"], expected)

    def test_graphql_uses_session_timeout(self):
        """gql always passes a timeout, so it must get the config's."""
        config = Config(client_key_id="key", client_access_key="secret", timeout=7)
        graph_client = GraphClient(config)

        with mock.patch("requests.Session.send") as mock_send:
            mock_send.return_value.status_code = 200
            mock_send.return_value.json.return_value = {"data": {"ok": True}}
            mock_send.return_value.headers = {}
            try:
                graph_client.execute("query { ok }")
            except Exception:
                pass  # only the outgoing request matters

        self.assertEqual(mock_send.call_args.kwargs["timeout"], 7)


class TestTimeout(_ServerTestCase):
    """Slow responses time out, and read timeouts are retried."""

    def test_slow_response_times_out(self):
        """A response slower than the timeout fails fast."""
        self.script({"status": 200, "delay": 1})
        config = self.make_config(timeout=0.1, max_retries=0)

        start = time.monotonic()
        with self.assertRaises(requests.exceptions.ConnectionError):
            StriveClient(config).get("/api/v3/sleep_metrics")

        self.assertLess(time.monotonic() - start, 0.9)

    def test_read_timeout_is_retried(self):
        """A GET that times out is sent again."""
        self.script({"status": 200, "delay": 1}, {"status": 200, "body": "ok"})
        config = self.make_config(timeout=0.2, max_retries=2)

        resp = StriveClient(config).get("/api/v3/sleep_metrics")

        self.assertEqual(resp.text, "ok")
        self.assertEqual(self.request_count, 2)


class TestRetries(_ServerTestCase):
    """Retries on 429, 5xx and connection errors."""

    def test_status_retries(self):
        """Which responses are retried, and what the caller gets back."""
        ok = {"status": 200}
        cases = [
            ("5xx then success", "GET", [{"status": 502}, {"status": 503}, ok], 200, 3),
            # the final response is returned, not an exception from urllib3
            ("gives up after max retries", "GET", [{"status": 500}] * 5, 500, 4),
            ("4xx is not retried", "GET", [{"status": 404}, ok], 404, 1),
            (
                "long Retry-After is not waited for",
                "GET",
                [{"status": 503, "headers": {"Retry-After": "3600"}}, ok],
                503,
                1,
            ),
            # POST could be applied twice. graph_url is on the same host, so
            # this also checks only /graphql retries every method.
            ("POST is not retried after 5xx", "POST", [{"status": 503}, ok], 503, 1),
        ]
        config = self.make_config(max_retries=3)
        for name, method, responses, status, request_count in cases:
            with self.subTest(name):
                self.reset()
                self.script(*responses)

                resp = StriveClient(config).request(method, "/api/thing")

                self.assertEqual(resp.status_code, status)
                self.assertEqual(self.request_count, request_count)

    def test_honors_retry_after(self):
        """A short Retry-After is waited for before retrying."""
        self.script(
            {"status": 429, "headers": {"Retry-After": "1"}},
            {"status": 200, "body": "ok"},
        )
        config = self.make_config(max_retries=3)

        start = time.monotonic()
        resp = StriveClient(config).get("/api/v3/sleep_metrics")

        self.assertEqual(resp.status_code, 200)
        self.assertGreaterEqual(time.monotonic() - start, 0.9)

    def test_exponential_backoff(self):
        """Sleeps between retries double each time."""
        self.script({"status": 500}, {"status": 500}, {"status": 500}, {"status": 200})
        config = self.make_config(max_retries=3, backoff_factor=0.1)

        with mock.patch("urllib3.util.retry.time.sleep") as mock_sleep:
            StriveClient(config).get("/api/v3/sleep_metrics")

        # urllib3 2.x skips the sleep before the first retry; 1.26 sleeps 0
        sleeps = [c.args[0] for c in mock_sleep.call_args_list if c.args[0] > 0]
        self.assertEqual(sleeps, [0.2, 0.4])

    def test_retries_connection_errors(self):
        """Connection errors are retried for every method, even POST, since
        the request never reached the server."""
        session = build_http_session(max_retries=2, backoff_factor=0)
        refused = urllib3.exceptions.NewConnectionError(
            None,  # pyright: ignore[reportArgumentType]
            "refused",
        )

        with mock.patch(
            "urllib3.connectionpool.HTTPConnectionPool._make_request",
            side_effect=refused,
        ) as mock_request:
            with self.assertRaises(requests.exceptions.ConnectionError):
                session.post(self.base_url)

        self.assertEqual(mock_request.call_count, 3)

    def test_graphql_post_retried_after_5xx(self):
        """GraphQL queries are POSTs, so they are retried."""
        self.script(
            {"status": 503},
            {"status": 200, "body": {"data": {"user": {"id": "u1"}}}},
        )
        config = self.make_config(max_retries=3)

        result = GraphClient(config).execute("query { user { id } }")

        self.assertEqual(result, {"user": {"id": "u1"}})
        self.assertEqual(self.server.requests, [("POST", "/graphql")] * 2)

    def test_stream_client_retries(self):
        """Stream API GETs go through the retrying session."""
        self.script({"status": 504}, {"status": 200, "body": "a,b\n1,2\n"})
        config = self.make_config(max_retries=3)

        pages = list(StreamClient(config).get_data("/v2/streams/123"))

        self.assertEqual(pages, ["a,b\n1,2\n"])

    def test_stream_client_does_not_refresh_auth_on_429(self):
        """Rate limiting isn't an auth problem, so auth isn't refreshed."""
        self.script(*[{"status": 429, "body": {"error": "slow down"}}] * 2)
        config = self.make_config(max_retries=1)
        config.refresh_auth = mock.Mock(return_value=True)

        with self.assertRaises(errors.APIError):
            list(StreamClient(config).get_data("/v2/streams/123"))

        config.refresh_auth.assert_not_called()


class TestSleepMetricsRetries(_ServerTestCase):
    """A failed chunk is retried instead of losing the whole pull."""

    @staticmethod
    def _chunk(day):
        """A successful response for one chunk of sleep metrics."""
        return {
            "status": 200,
            "body": {"data": {"sleep_metrics_healthkit": [{"date": day}]}},
        }

    def test_failed_chunk_is_retried(self):
        """A 503 on the second chunk is retried and both chunks are kept."""
        self.script(
            self._chunk("2024-12-01"),
            {"status": 503},
            self._chunk("2025-01-01"),
        )
        config = self.make_config(max_retries=3)

        metrics = get_sleep_metrics(
            "patient-1",
            date(2024, 12, 1),
            date(2025, 1, 15),
            client=StriveClient(config),
        )

        self.assertEqual(metrics, [{"date": "2024-12-01"}, {"date": "2025-01-01"}])
        self.assertEqual(self.request_count, 3)
