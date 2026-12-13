"""
Purpose: Provides utility functions.
Functionality: Contains helper functions for time conversion, and timestamps.
Connection: Utility functions are used across different modules for common tasks.

"""

import copy
import re
from datetime import datetime, timezone
from typing import Any

SECONDS_MAP = {
    "us": 1 / 10**6,
    "ms": 1 / 10**3,
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
}
"""Map used to convert time strings to seconds"""

time_string_format_regex = r"(\d+)(us|ms|s|m|h|d)"
"""One number and unit of a time string"""


def validate_time_string(time_string) -> bool:
    """Validate that a time string consists of numbers with units only, like 90s or 1m30s"""
    return bool(re.fullmatch(f"(?:{time_string_format_regex})+", time_string))


def time_string_to_seconds(time_string) -> float:
    """Convert a time string with units to a float"""
    matches = re.findall(time_string_format_regex, time_string)
    seconds = 0.0
    for match in matches:
        value_part = match[0]
        unit_part = match[1]
        seconds += float(value_part) * SECONDS_MAP[unit_part]
    return seconds


UNITS_IN_MICROSECONDS = [("h", 3_600_000_000), ("m", 60_000_000), ("s", 1_000_000), ("ms", 1_000), ("us", 1)]
"""The units scale_time_string writes, largest first"""


def scale_time_string(value: str, factor: float) -> str:
    """
    A time string divided by factor, like 1m for 10m and 10, in whole microseconds

    A time above 0 stays at least 1us, so it does not turn into 0. A time of 0 stays as written.
    """
    seconds = time_string_to_seconds(value)
    if seconds == 0:
        return value
    rest = max(1, round(seconds * 1_000_000 / factor))
    parts = []
    for unit, size in UNITS_IN_MICROSECONDS:
        count, rest = divmod(rest, size)
        if count:
            parts.append(f"{count}{unit}")
    return "".join(parts)


def to_milliseconds(seconds):
    """Convert seconds to milliseconds"""
    return seconds * 10**3


def to_microseconds(seconds):
    """Convert seconds to microseconds"""
    return seconds * 10**6


def utc_timestamp() -> float:
    """Get the current time in"""
    return datetime.now(timezone.utc).timestamp()


def humanize_utc_timestamp(timestamp):
    """Return a human-readable version of a timestamp"""
    # naive like utcfromtimestamp, which Python 3.12 deprecates
    return datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None)


def merge_patch(target: Any, patch: Any) -> Any:
    """
    target with patch applied as a JSON merge patch, RFC 7386: mappings merge key by key, a null removes a key, and
    anything else, lists included, replaces what was there. Neither argument is changed
    """
    if not isinstance(patch, dict):
        return copy.deepcopy(patch)
    result = copy.deepcopy(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result
