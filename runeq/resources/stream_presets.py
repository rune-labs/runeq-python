"""
Filters for common streams, to pass to
:func:`~runeq.resources.stream_metadata.get_patient_stream_metadata`.

Presets are named by what they measure, so callers don't need to know
ingestion details such as ``algorithm="ingest-strive-applewatch-md.0"``::

    from runeq.resources.stream_metadata import get_patient_stream_metadata
    from runeq.resources.stream_presets import TREMOR

    streams = get_patient_stream_metadata(patient_id, **TREMOR)

Presets are shared dicts: copy one before changing it::

    mild_tremor = {**TREMOR, "severity": "mild"}

"""

from typing import Any

# Presets are typed dict[str, Any], not dict[str, str]: unpacking a
# dict[str, str] with ** fails type checks against the client parameter of
# get_patient_stream_metadata.

_MM4PD = {
    "algorithm": "ingest-strive-applewatch-md.0",
    # Ingestion also writes each stream under a merged device_id="all", which
    # covers every device without the per-device copies.
    "device_id": "all",
    "category": "symptom",
}

_HEALTHKIT = {"algorithm": "ingest-strive-healthkit.1", "device_id": "all"}

#: Percentage of time with tremor (MM4PD), one stream per ``severity``,
#: including an ``"all"`` stream that combines the other severities. Streams
#: also contain rows the backend aggregated over longer windows: keep only
#: rows with ``measurement_duration_ns`` of 60s for minute-level data. The
#: same applies to the other MM4PD presets.
TREMOR: dict[str, Any] = {
    **_MM4PD,
    "measurement": "tremor",
    "stream_type_id": "percentage",
}

#: Duration of tremor measurements (MM4PD), one stream per ``severity``,
#: including ``"all"``.
TREMOR_DURATION: dict[str, Any] = {**TREMOR, "stream_type_id": "duration"}

#: Percentage of time with dyskinesia (MM4PD).
DYSKINESIA: dict[str, Any] = {
    **_MM4PD,
    "measurement": "dyskinesia",
    "stream_type_id": "percentage",
}

#: Duration of dyskinesia measurements (MM4PD).
DYSKINESIA_DURATION: dict[str, Any] = {**DYSKINESIA, "stream_type_id": "duration"}

#: Step count. Only the watch is selected because the phone reports
#: overlapping steps.
STEP_COUNT: dict[str, Any] = {
    **_HEALTHKIT,
    "category": "motion",
    "measurement": "step_count",
    "source_device": "apple_watch",
}

#: Time asleep, as spans.
SLEEP: dict[str, Any] = {
    **_HEALTHKIT,
    "stream_type_id": "span",
    "category": "sleep",
    "measurement": "sleep_state",
    "sleep_status": "asleep",
    "source_device": "apple_health",
}

#: StrivePD app diagnostics, e.g. the device's timezone.
DIAGNOSTICS: dict[str, Any] = {
    "algorithm": "ingest-rune-events.0",
    "category": "device_info",
    "measurement": "diagnostics",
    "log_type": "settings",
}
