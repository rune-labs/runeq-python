"""
Tests for inferring patient timezones.

"""

import json
from unittest import TestCase, mock

import pandas as pd

from runeq.resources.timezone import get_patient_timezone, to_local_time

DIAGNOSTICS = "ingest-rune-events.0"
SLEEP = "ingest-strive-healthkit.1"


def _page(rows: list[tuple[int, object]]) -> str:
    """
    Return a CSV page of (time, event) rows, as returned by the stream API.
    Dict and list events are JSON-encoded, None is an empty value.

    """
    events = [
        json.dumps(event) if isinstance(event, (dict, list)) else event
        for _, event in rows
    ]
    df = pd.DataFrame(
        {
            "time": [time for time, _ in rows],
            "event": events,
            "measurement_duration_ns": 0,
        }
    )
    return df.to_csv(index=False)


class TestGetPatientTimezone(TestCase):
    """
    Unit tests for get_patient_timezone.

    """

    def setUp(self):
        """
        Patch the API calls. self.streams maps algorithm to a list of stream
        IDs, and self.pages maps stream ID to its CSV pages.

        """
        self.streams: dict[str, list[str]] = {DIAGNOSTICS: [], SLEEP: []}
        self.pages: dict[str, list[str]] = {}
        self.pages_read: list[str] = []

        def get_metadata(algorithm, **_):
            return [mock.Mock(id=stream_id) for stream_id in self.streams[algorithm]]

        def get_data(stream_id, **_):
            for page in self.pages[stream_id]:
                self.pages_read.append(stream_id)
                yield page

        self.get_metadata = self._patch("get_patient_stream_metadata", get_metadata)
        self.get_data = self._patch("get_stream_data", get_data)

    def _patch(self, name, side_effect):
        patcher = mock.patch(
            f"runeq.resources.timezone.{name}", side_effect=side_effect
        )
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_sources(self):
        """
        Test the timezone comes from diagnostics, then sleep, then UTC.

        """
        ny = {"system_timezone_identifier": "America/New_York"}
        london = {"time_zone": "Europe/London"}
        NY, LONDON = "America/New_York", "Europe/London"
        cases = [
            ("diagnostics", {"d1": [[(1, ny)]]}, {"s1": [[(1, london)]]}, NY),
            (
                "earliest row in a page",
                {
                    "d1": [
                        [
                            (3, {"system_timezone_identifier": "Asia/Tokyo"}),
                            (2, {}),
                            (1, ny),
                        ]
                    ]
                },
                {},
                NY,
            ),
            (
                "earliest across streams",
                {
                    "d1": [[(5, {"system_timezone_identifier": "Asia/Tokyo"})]],
                    "d2": [[(2, ny)]],
                },
                {},
                NY,
            ),
            (
                "later page",
                {"d1": [[(1, {})], [(2, ny)]]},
                {"s1": [[(1, london)]]},
                NY,
            ),
            (
                "skip diagnostics without a valid timezone",
                {
                    "d1": [
                        [
                            (1, {}),
                            (2, None),
                            (3, {"system_timezone_identifier": "Mars/Olympus_Mons"}),
                            (4, {"system_timezone_identifier": ""}),
                            (5, {"system_timezone_identifier": 7}),
                            (6, ["not", "a", "dict"]),
                            (7, "not json"),
                        ]
                    ]
                },
                {"s1": [[(1, london)]]},
                LONDON,
            ),
            ("no diagnostic streams", {}, {"s1": [[(1, london)]]}, LONDON),
            ("no diagnostic data", {"d1": [[]]}, {"s1": [[(1, london)]]}, LONDON),
            ("no streams", {}, {}, "UTC"),
            (
                "no timezone in any data",
                {"d1": [[(1, {})]]},
                {"s1": [[(1, {})]]},
                "UTC",
            ),
        ]
        for name, diagnostics, sleep, expected in cases:
            with self.subTest(name):
                self.streams = {DIAGNOSTICS: list(diagnostics), SLEEP: list(sleep)}
                self.pages = {
                    stream_id: [_page(rows) for rows in pages]
                    for stream_id, pages in {**diagnostics, **sleep}.items()
                }

                self.assertEqual(expected, get_patient_timezone("p1", 0, 100))

    def test_stops_early(self):
        """
        Test each stream stops paging at its first timezone, and sleep data
        isn't fetched when diagnostics have one.

        """
        tz = {"system_timezone_identifier": "UTC"}
        self.streams = {DIAGNOSTICS: ["d1", "d2"], SLEEP: ["s1"]}
        self.pages = {
            "d1": [_page([(1, {})]), _page([(2, tz)]), _page([(3, tz)])],
            "d2": [_page([(1, tz)]), _page([(2, tz)])],
        }

        get_patient_timezone("p1", 0, 100)

        self.assertEqual(["d1", "d1", "d2"], self.pages_read)
        self.get_metadata.assert_called_once()

    def test_clients(self):
        """
        Test the clients and time range are passed to the API calls.

        """
        graph_client = mock.Mock()
        stream_client = mock.Mock()
        self.streams = {DIAGNOSTICS: ["d1"], SLEEP: ["s1"]}
        self.pages = {"d1": [_page([(1, {})])], "s1": [_page([(1, {})])]}

        get_patient_timezone(
            "p1", 10, 20, graph_client=graph_client, stream_client=stream_client
        )

        self.assertEqual(2, self.get_metadata.call_count)
        for call in self.get_metadata.call_args_list:
            self.assertEqual("p1", call.kwargs["patient_id"])
            self.assertIs(graph_client, call.kwargs["client"])
        self.assertEqual(2, self.get_data.call_count)
        for call in self.get_data.call_args_list:
            self.assertEqual(10, call.kwargs["start_time"])
            self.assertEqual(20, call.kwargs["end_time"])
            self.assertIs(stream_client, call.kwargs["client"])


class TestToLocalTime(TestCase):
    """
    Unit tests for to_local_time.

    """

    def test_conversion(self):
        """
        Test supported time formats are converted to local time.

        """
        expected = pd.Timestamp("2024-01-01 12:00", tz="UTC").tz_convert(
            "America/Los_Angeles"
        )
        cases = [
            ("unix seconds", [1704110400], "s"),
            ("unix nanoseconds", [1704110400 * 10**9], "ns"),
            ("unix float seconds", [1704110400.0], "s"),
            ("iso string", ["2024-01-01T12:00:00Z"], "s"),
            (
                "iso strings with mixed precision",
                ["2024-01-01T12:00:00Z", "2024-01-01T12:00:00.123456Z"],
                "s",
            ),
            ("iso string with offset", ["2024-01-01T04:00:00-08:00"], "s"),
            ("naive datetime", [pd.Timestamp("2024-01-01 12:00")], "s"),
            ("aware datetime", [pd.Timestamp("2024-01-01 12:00", tz="UTC")], "s"),
        ]
        for name, values, unit in cases:
            with self.subTest(name):
                df = pd.DataFrame({"when": values, "x": range(len(values))})
                local = to_local_time(
                    df, "America/Los_Angeles", column="when", unit=unit
                )

                self.assertEqual(expected, local["when"].iloc[0].floor("s"))
                self.assertEqual(["when", "x"], list(local.columns))
                self.assertEqual(values[0], df["when"].iloc[0])

    def test_invalid_timezone(self):
        """
        Test an invalid timezone raises a ValueError.

        """
        df = pd.DataFrame({"time": [0]})
        for timezone in ["Mars/Olympus_Mons", ""]:
            with self.subTest(timezone), self.assertRaises(ValueError):
                to_local_time(df, timezone)
