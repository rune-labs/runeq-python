"""
Tests for stream presets.

"""

from unittest import TestCase, mock

from runeq.resources import stream_presets
from runeq.resources.stream_metadata import get_patient_stream_metadata
from runeq.resources.stream_presets import TREMOR


class TestStreamPresets(TestCase):
    """
    Unit tests for the stream presets.

    """

    @mock.patch("runeq.resources.stream_metadata.get_patient")
    def test_presets(self, _):
        """
        Test each preset sends the expected filters when passed to
        get_patient_stream_metadata.

        """
        mm4pd = {
            "algorithm": "ingest-strive-applewatch-md.0",
            "deviceId": "patient-p1,device-all",
        }
        healthkit = {
            "algorithm": "ingest-strive-healthkit.1",
            "deviceId": "patient-p1,device-all",
        }
        cases = {
            "TREMOR": {
                **mm4pd,
                "streamTypeId": "percentage",
                "parameters": {"category": "symptom", "measurement": "tremor"},
            },
            "TREMOR_DURATION": {
                **mm4pd,
                "streamTypeId": "duration",
                "parameters": {"category": "symptom", "measurement": "tremor"},
            },
            "DYSKINESIA": {
                **mm4pd,
                "streamTypeId": "percentage",
                "parameters": {"category": "symptom", "measurement": "dyskinesia"},
            },
            "DYSKINESIA_DURATION": {
                **mm4pd,
                "streamTypeId": "duration",
                "parameters": {"category": "symptom", "measurement": "dyskinesia"},
            },
            "STEP_COUNT": {
                **healthkit,
                "streamTypeId": None,
                "parameters": {
                    "category": "motion",
                    "measurement": "step_count",
                    "source_device": "apple_watch",
                },
            },
            "SLEEP": {
                **healthkit,
                "streamTypeId": "span",
                "parameters": {
                    "category": "sleep",
                    "measurement": "sleep_state",
                    "sleep_status": "asleep",
                    "source_device": "apple_health",
                },
            },
            "DIAGNOSTICS": {
                "algorithm": "ingest-rune-events.0",
                "deviceId": None,
                "streamTypeId": None,
                "parameters": {
                    "category": "device_info",
                    "measurement": "diagnostics",
                    "log_type": "settings",
                },
            },
        }
        for name, expected in cases.items():
            with self.subTest(name):
                preset = getattr(stream_presets, name)
                original = dict(preset)
                client = mock.Mock()
                client.execute.return_value = {
                    "streamList": {"pageInfo": {"endCursor": None}, "streams": []}
                }

                get_patient_stream_metadata("p1", **preset, client=client)

                filters = client.execute.call_args.kwargs["filters"]
                filters["parameters"] = {
                    param["key"]: param["value"] for param in filters["parameters"]
                }
                self.assertEqual({**expected, "patientId": "p1"}, filters)
                self.assertEqual(original, preset)

    @mock.patch("runeq.resources.stream_metadata.global_graph_client")
    @mock.patch("runeq.resources.stream_metadata.get_patient")
    def test_documented_usage(self, _, global_graph_client):
        """
        Test the documented usage, which pyright also checks: unpacking a
        preset, or a modified copy, without passing a client.

        """
        client = global_graph_client.return_value
        client.execute.return_value = {
            "streamList": {"pageInfo": {"endCursor": None}, "streams": []}
        }

        get_patient_stream_metadata("p1", **TREMOR)
        get_patient_stream_metadata("p1", **{**TREMOR, "severity": "mild"})

        self.assertEqual(2, client.execute.call_count)
        self.assertNotIn("severity", TREMOR)
