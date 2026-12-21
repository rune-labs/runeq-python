"""
Internal types and utilities. Not intended for external use.

"""

import time
from datetime import date, datetime
from typing import overload

_time_type = int | float | date | datetime


@overload
def _time_type_to_unix_secs(t: _time_type) -> int | float: ...


@overload
def _time_type_to_unix_secs(t: None) -> None: ...


def _time_type_to_unix_secs(t: _time_type | None) -> int | float | None:
    """Standardize time input as timestamp (in unix secs). None is passed
    through."""
    if isinstance(t, datetime):
        return t.timestamp()
    elif isinstance(t, date):
        return time.mktime(t.timetuple())
    else:
        return t
