"""
Infer a patient's timezone and convert timestamps to patient-local time.

"""

import json
from collections.abc import Callable
from io import StringIO
from typing import Literal, cast

import pandas as pd

from .client import GraphClient, StreamClient
from .internal import _time_type
from .stream import get_stream_data
from .stream_metadata import StreamMetadataSet, get_patient_stream_metadata

DEFAULT_TIMEZONE = "UTC"

TimestampUnit = Literal["s", "ms", "us", "ns"]

_PANDAS_2 = int(pd.__version__.split(".")[0]) >= 2

_TimezoneSource = Callable[
    [str, _time_type, _time_type, GraphClient | None, StreamClient | None],
    str | None,
]


def _is_valid_timezone(name: object) -> bool:
    """Whether pandas can convert to this timezone."""
    if not isinstance(name, str) or not name:
        return False
    try:
        pd.Timestamp(0, tz="UTC").tz_convert(name)
    except (KeyError, ValueError, TypeError):
        return False
    return True


def _page_timezone(page: str, key: str) -> tuple[float, str] | None:
    """Return the (time, timezone) of the earliest valid timezone in a page."""
    df = pd.read_csv(StringIO(page), usecols=["time", "event"])
    for time, event in df.sort_values(by="time", kind="stable").itertuples(index=False):
        if not isinstance(event, str):
            continue
        try:
            payload = json.loads(event)
        except ValueError:
            continue
        if isinstance(payload, dict) and _is_valid_timezone(payload.get(key)):
            return time, payload[key]
    return None


def _first_event_timezone(
    streams: StreamMetadataSet,
    key: str,
    start_time: _time_type,
    end_time: _time_type,
    stream_client: StreamClient | None,
) -> str | None:
    """
    Return the earliest valid timezone found under `key` in the event
    payloads of the streams.

    Pages are fetched lazily and each stream stops at its first match, so
    long time ranges don't download every event.

    """
    found = []
    for stream in streams:
        pages = get_stream_data(
            stream.id,
            start_time=start_time,
            end_time=end_time,
            format="csv",
            timestamp="unix",
            client=stream_client,
        )
        for page in pages:
            match = _page_timezone(cast(str, page), key)
            if match:
                found.append(match)
                break

    if not found:
        return None
    return min(found, key=lambda match: match[0])[1]


def _timezone_from_diagnostics(
    patient_id: str,
    start_time: _time_type,
    end_time: _time_type,
    graph_client: GraphClient | None,
    stream_client: StreamClient | None,
) -> str | None:
    # StrivePD reports diagnostics whenever the app is opened, so they are
    # the most frequent source, but older app versions omit the timezone.
    streams = get_patient_stream_metadata(
        patient_id=patient_id,
        algorithm="ingest-rune-events.0",
        category="device_info",
        measurement="diagnostics",
        log_type="settings",
        client=graph_client,
    )
    return _first_event_timezone(
        streams, "system_timezone_identifier", start_time, end_time, stream_client
    )


def _timezone_from_sleep(
    patient_id: str,
    start_time: _time_type,
    end_time: _time_type,
    graph_client: GraphClient | None,
    stream_client: StreamClient | None,
) -> str | None:
    # Ingestion also writes each stream under a merged device_id="all", which
    # covers every device without fetching the per-device copies.
    streams = get_patient_stream_metadata(
        patient_id=patient_id,
        device_id="all",
        stream_type_id="span",
        algorithm="ingest-strive-healthkit.1",
        sleep_status="asleep",
        source_device="apple_health",
        client=graph_client,
    )
    return _first_event_timezone(
        streams, "time_zone", start_time, end_time, stream_client
    )


# Sources are tried in order. Add new data sources here.
_TIMEZONE_SOURCES: tuple[_TimezoneSource, ...] = (
    _timezone_from_diagnostics,
    _timezone_from_sleep,
)


def get_patient_timezone(
    patient_id: str,
    start_time: _time_type,
    end_time: _time_type,
    graph_client: GraphClient | None = None,
    stream_client: StreamClient | None = None,
) -> str:
    """
    Infer a patient's timezone from their data in a time range.

    The timezone is taken from the earliest StrivePD diagnostic event in the
    range that reports one, then from the earliest Apple Health sleep record.
    If neither has a valid timezone, UTC is returned.

    Args:
        patient_id: Patient ID
        start_time: Start of the time range, as a unix timestamp (in seconds)
            or a datetime.date.
        end_time: End of the time range, as a unix timestamp (in seconds) or
            a datetime.date.
        graph_client: If specified, this client is used to fetch metadata
            from the API. Otherwise, the global GraphClient is used.
        stream_client: If specified, this client is used to fetch data from
            the API. Otherwise, the global StreamClient is used.

    Returns:
        An IANA timezone name, e.g. "America/Los_Angeles".

    Raises:
        RuneError: if the patient is not found or not accessible.

    """
    for source in _TIMEZONE_SOURCES:
        timezone = source(patient_id, start_time, end_time, graph_client, stream_client)
        if timezone:
            return timezone

    return DEFAULT_TIMEZONE


def to_local_time(
    df: pd.DataFrame,
    timezone: str,
    column: str = "time",
    unit: TimestampUnit = "s",
) -> pd.DataFrame:
    """
    Convert a dataframe's time column to timezone-aware local datetimes.

    Args:
        df: Dataframe with a time column.
        timezone: IANA timezone name, e.g. from :func:`get_patient_timezone`.
        column: Name of the time column.
        unit: Unit of numeric timestamps ("s", "ms", "us" or "ns"), e.g.
            "ns" for data fetched with ``timestamp="unixns"``. Ignored for
            string and datetime columns.

    Returns:
        A new dataframe with the column converted. ISO strings, unix
        timestamps and timezone-naive datetimes are treated as UTC.

    Raises:
        ValueError: if the timezone is not a valid IANA timezone name.

    """
    if not _is_valid_timezone(timezone):
        raise ValueError(f"Invalid timezone: {timezone!r}")

    values = df[column]
    if pd.api.types.is_datetime64_any_dtype(values):
        times = pd.to_datetime(values, utc=True)
    elif pd.api.types.is_numeric_dtype(values):
        times = pd.to_datetime(values, unit=unit, utc=True)
    elif _PANDAS_2:
        # Stream API timestamps vary in fractional-second precision, which
        # pandas 2 only parses reliably as ISO8601.
        times = pd.to_datetime(values, utc=True, format="ISO8601")
    else:
        times = pd.to_datetime(values, utc=True)

    return df.assign(**{column: times.dt.tz_convert(timezone)})
