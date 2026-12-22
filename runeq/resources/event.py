"""
Events are created by users of the StrivePD app. They fall into
many different categories, including:

    - Activities (manually logged or ingested from HealthKit)
    - Medication and supplement logs
    - Symptom logs
    - Wellbeing logs
    - Free text notes
    - etc.

Utility functions are provided to query events of specific types.
Other event categories may exist: use the get_patient_events function to
fetch events of any type.

NOTE: Many StrivePD events are also queryable as **streams** (with the algorithm `ingest-rune-events`).
The stream representation of the data is **less reliable** and may not reflect the latest state
of user data. **We recommend using this module to query StrivePD Events, whenever possible.**

"""

import json
from collections.abc import Iterable

import pandas as pd

from .client import GraphClient, global_graph_client
from .common import ItemBase, ItemSet
from .internal import _time_type, _time_type_to_unix_secs


class Event(ItemBase):
    """
    A single event.

    """

    def __init__(
        self,
        id: str,
        patient_id: str,
        start_time: float,
        end_time: float | None,
        classification: dict,
        display_name: str,
        payload: dict | None = None,
        method: str | None = None,
        **attributes,
    ):
        """
        Initialize an Event: an item recorded by a user of the StrivePD app.

        Args:
            id: Event ID
            patient_id: Patient ID
            start_time: Start time of the event
            end_time: End time of the event
            classification: Event classification (see below for details).
            display_name: display name of the event
            payload: Event payload
            **attributes: additional event metadata (included in the dict
                representation of the Event).

        Event classification is a three-level hierarchy, represented as a
        dictionary with 2 or 3 keys:

            - **namespace**: the general source of the event (e.g. "patient")
            - **category**: the type of event (e.g. "activity", "medication")
            - **enum**: a specific enumeration within the category (e.g. "running").
              Not all events have an enumeration.

        Note that this classification uses similar (but not identical!) terminology to
        the events that are queryable through the V2 Stream API.

        """
        self.patient_id = patient_id
        self.start_time = start_time
        self.end_time = end_time

        # validate classification
        expected_keys = {"namespace", "category"}
        missing_keys = expected_keys - classification.keys()
        if missing_keys:
            raise ValueError(f"Classification missing required keys: {missing_keys}")

        self.classification = classification

        self.display_name = display_name
        self.payload = payload or {}
        self.method = method

        super().__init__(
            id=id,
            patient_id=patient_id,
            start_time=start_time,
            end_time=end_time,
            classification=classification,
            display_name=display_name,
            payload=payload,
            method=method,
            **attributes,
        )

    def __repr__(self):
        """
        Override repr, to include start time and name

        """
        return (
            f"{self.__class__.__name__}("
            f'name="{self.display_name}", start_time={self.start_time})'
        )


class EventSet(ItemSet[Event]):
    """
    A collection of Events.

    """

    def __init__(self, items: Iterable[Event] = ()):
        """
        Initialize with Events.

        """
        super().__init__(items=items)

    @property
    def _item_class(self) -> type[ItemBase]:
        """
        Instance type of items in this set.

        """
        return Event

    def to_dataframe(self, flatten: bool = False) -> pd.DataFrame:
        """
        Return a dataframe of events, sorted by time.

        Args:
            flatten: If True, replace the ``payload`` column with one column
                per payload field, named ``payload.<field>``. Nested fields
                are expanded too, e.g. a medication's
                ``payload.dosage_strength.quantity`` and
                ``payload.dosage_strength.unit``. Events without a field
                have a null value in its column. Lists are not expanded.
                Payloads that aren't JSON objects are kept in a ``payload``
                column.

        Raises:
            ValueError: if ``flatten`` is True and two payload fields, in the
                same or different events, flatten to the same column name
                (e.g. ``"a.b"`` and ``"a": {"b": ...}``).

        """
        df = super().to_dataframe()

        if not df.empty:
            df = df.sort_values(by=["start_time", "end_time"])
            df = df.reset_index(drop=True)

            # parse classification into fields (for easier querying)
            df["namespace"] = df.classification.apply(lambda x: x.get("namespace"))
            df["category"] = df.classification.apply(lambda x: x.get("category"))
            df["enum"] = df.classification.apply(lambda x: x.get("enum"))

            # parse datetime columns
            df["start_time"] = pd.to_datetime(df["start_time"], unit="s")
            df["end_time"] = pd.to_datetime(df["end_time"], unit="s")
            df["created_at"] = pd.to_datetime(df["created_at"], unit="s")
            df["updated_at"] = pd.to_datetime(df["updated_at"], unit="s")

        # Reorder columns (dropping classification)
        df = df.reindex(
            columns=[
                "patient_id",
                "start_time",
                "end_time",
                "namespace",
                "category",
                "enum",
                "display_name",
                "method",
                "payload",
                "tags",
                "created_at",
                "updated_at",
                "id",
            ]
        )

        if flatten:
            df = _flatten_payload_column(df)

        return df


def _flatten_dict(
    value: dict,
    prefix: str,
    path: tuple[str, ...],
    flat: dict,
    parents: set[str],
    paths: dict[str, tuple[str, ...]],
) -> None:
    """
    Flatten nested dicts into ``flat`` with dotted keys, recording the names
    of nested dicts in ``parents``.

    ``paths`` maps each column name to the key path it came from, shared
    across events, so different paths that flatten to the same name (e.g.
    ``"a.b"`` and ``"a": {"b": ...}``) are caught.

    """
    for key, item in value.items():
        name = f"{prefix}.{key}"
        item_path = (*path, key)
        if isinstance(item, dict):
            parents.add(name)
            if item:
                _flatten_dict(item, name, item_path, flat, parents, paths)
                continue
            # keep a null column for an empty object
            item = None

        if paths.setdefault(name, item_path) != item_path:
            raise ValueError(f"Payload fields flatten to the same column: {name}")
        flat[name] = item


def _flatten_payload_column(df: pd.DataFrame) -> pd.DataFrame:
    """Replace the payload column with one column per (nested) field."""
    rows = []
    parents: set[str] = set()
    paths: dict[str, tuple[str, ...]] = {}
    for payload in df["payload"]:
        flat: dict = {}
        if isinstance(payload, dict):
            _flatten_dict(payload, "payload", (), flat, parents, paths)
        elif payload is not None:
            # not a JSON object: keep the value rather than drop it
            flat["payload"] = payload
        rows.append(flat)

    payload_df = pd.DataFrame(rows, index=df.index)

    # A field that's null for some events and a dict for others (e.g.
    # dosage_strength) yields both "payload.x" and "payload.x.*" columns.
    # Drop the parent when it holds no values of its own. A parent without
    # child columns (only ever an empty object) is kept as a null column.
    columns = set(payload_df.columns)
    for column in parents & columns:
        has_children = any(c.startswith(f"{column}.") for c in columns)
        if has_children and payload_df[column].isna().all():
            payload_df = payload_df.drop(columns=column)

    payload_columns = sorted(payload_df.columns)
    columns = list(df.columns)
    position = columns.index("payload")
    ordered = columns[:position] + payload_columns + columns[position + 1 :]

    return pd.concat([df.drop(columns="payload"), payload_df], axis=1)[ordered]


# GraphQL query to get patient events
_EVENT_GQL_QUERY = """
query getEventList(
    $patient_id: ID!,
    $cursor: Cursor,
    $start_time: Float!,
    $end_time: Float!,
    $include_filters: [EventClassificationFilter],
) {
    patient(id: $patient_id) {
        eventList(
            startTime: $start_time,
            endTime: $end_time,
            cursor: $cursor,
            includeFilters: $include_filters,
        ) {
            events {
                id
                display_name: displayName
                custom_detail: customDetail {
                    display_name: displayName
                }
                duration {
                    start_time: startTime
                    end_time: endTime
                    end_time_max: endTimeMax
                }
                payload
                classification {
                    namespace
                    category
                    enum
                }
                tags {
                    name
                }
                method
                created_at: createdAt
                updated_at: updatedAt
            }
            pageInfo {
                endCursor
            }
        }
    }
}
"""

# Each event query may only fetch up to 90 days of data
MAX_QUERY_RANGE_SECS = 90 * 24 * 60 * 60


def _iter_events(
    patient_id: str,
    start_time: _time_type,
    end_time: _time_type,
    include_filters: list | None = None,
    client: GraphClient | None = None,
):
    """Query events for a patient and iterate over the results.
    Formats each event as kwargs that can be passed to Event.

    """
    graph_client = client or global_graph_client()
    start_time = _time_type_to_unix_secs(start_time)
    end_time = _time_type_to_unix_secs(end_time)

    next_cursor = None

    variables = {}
    if include_filters:
        variables["include_filters"] = include_filters

    # query 90 days of events at a time
    current_start_time = start_time
    while current_start_time < end_time:
        current_end_time = min(current_start_time + MAX_QUERY_RANGE_SECS, end_time)

        result = graph_client.execute(
            statement=_EVENT_GQL_QUERY,
            # GraphQL variables
            patient_id=patient_id,
            cursor=next_cursor,
            start_time=current_start_time,
            end_time=current_end_time,
            **variables,
        )

        # If the patient has no events, GraphQL will return None (not empty) - we need to explicitly
        # check for None here, and otherwise set it to an empty dictionary.
        event_list = result["patient"].get("eventList") or {}
        for event in event_list.get("events", []):
            _reformat_event(event)
            yield Event(patient_id=patient_id, **event)

        # when pagination is exhausted for this time range, move to the
        # next time window (if any)
        next_cursor = event_list.get("pageInfo", {}).get("endCursor")
        if not next_cursor:
            current_start_time = current_end_time


def _reformat_event(event: dict):
    """Reformat event in place, so it can be passed as kwargs to initialize Event."""
    # replace duration with start and end time
    duration = event.pop("duration") or {}
    event["start_time"] = duration.get("start_time")

    end_time = duration["end_time"]
    end_time_max = duration["end_time_max"]
    if end_time_max is not None:
        end_time = end_time_max

    event["end_time"] = end_time

    # set a single display name, using custom_detail if available
    custom_detail = event.pop("custom_detail") or {}
    custom_name = custom_detail.get("display_name")
    if custom_name:
        event["display_name"] = custom_name

    # parse the payload as JSON
    payload = event.pop("payload") or "{}"
    event["payload"] = json.loads(payload)

    # flatten tag names into a list
    tags = event.pop("tags") or []
    event["tags"] = [tag["name"] for tag in tags]


def get_patient_events(
    patient_id: str,
    start_time: _time_type,
    end_time: _time_type,
    include_filters: list | None = None,
    client: GraphClient | None = None,
) -> EventSet:
    """Fetch a patient's Events, in an optional time range.

    Args:
        patient_id: Patient ID
        start_time: Optional start time for the query range
        end_time: Optional end time for the query range
        include_filters: Event classification filters to include. If
            this is not specified, all events are returned.
        client: GraphClient instance (optional)

    """
    events = _iter_events(
        patient_id=patient_id,
        start_time=start_time,
        end_time=end_time,
        include_filters=include_filters,
        client=client,
    )

    return EventSet(events)


def get_patient_activity_events(
    patient_id: str,
    start_time: _time_type,
    end_time: _time_type,
    client: GraphClient | None = None,
) -> EventSet:
    """Fetch a patient's activity Events.

    This includes activities that were manually logged through the
    StrivePD app and activities ingested from HealthKit (which can
    come from third party apps or devices).

    """
    include_filters = [
        {
            "namespace": "patient",
            "category": "activity",
            "enum": "*",
        }
    ]
    return get_patient_events(
        patient_id=patient_id,
        start_time=start_time,
        end_time=end_time,
        include_filters=include_filters,
        client=client,
    )


def get_patient_medication_events(
    patient_id: str,
    start_time: _time_type,
    end_time: _time_type,
    client: GraphClient | None = None,
) -> EventSet:
    """Fetch a patient's medication Events, as recorded through
    the StrivePD app.

    NOTES:

    - There are several ways to log a medication in StrivePD,
      including an "autolog" feature that automatically records a
      medication on a schedule. The "method" attribute of the Event
      object indicates how the medication event was created.
    - The display name for custom medications is only queryable by
      certain user roles. These event logs will default to a generic
      display name.

    """
    include_filters = [
        {
            "namespace": "patient",
            "category": "medication",
            "enum": "*",
        },
    ]
    return get_patient_events(
        patient_id=patient_id,
        start_time=start_time,
        end_time=end_time,
        include_filters=include_filters,
        client=client,
    )


def get_patient_symptom_events(
    patient_id: str,
    start_time: _time_type,
    end_time: _time_type,
    client: GraphClient | None = None,
) -> EventSet:
    """Fetch a patient's symptom Events, as recorded through
    the StrivePD app.

    """
    include_filters = [
        {
            "namespace": "patient",
            "category": "symptom",
            "enum": "*",
        },
    ]
    return get_patient_events(
        patient_id=patient_id,
        start_time=start_time,
        end_time=end_time,
        include_filters=include_filters,
        client=client,
    )


def get_patient_wellbeing_events(
    patient_id: str,
    start_time: _time_type,
    end_time: _time_type,
    client: GraphClient | None = None,
) -> EventSet:
    """Fetch a patient's wellbeing Events, as recorded through
    the StrivePD app.

    """
    include_filters = [
        {
            "namespace": "patient",
            "category": "wellbeing",
            "enum": "*",
        }
    ]
    return get_patient_events(
        patient_id=patient_id,
        start_time=start_time,
        end_time=end_time,
        include_filters=include_filters,
        client=client,
    )
