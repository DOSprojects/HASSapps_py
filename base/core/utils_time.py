"""Utils time: timezone-aware time utilities for application code.

``LocalTime`` wraps one IANA time zone, so every function that needs "now" or a local date uses the context instead of a global time zone.

Public API:

  - Timestamps (wall clock, Unix seconds):

    - ``now_timestamp()``: the current timestamp in seconds, with a fraction
    - ``now_timestamp_int()``: the current timestamp in whole seconds
    - ``utc_timestr_to_timestamp(text, pattern)``: a UTC date-time string as a timestamp
    - ``timestamp_age_sec(raw, now=None)``: the seconds elapsed since an ISO time, for example the ``last_updated`` of an entity state
  - Monotonic clock (never goes back; for intervals, timeouts and ages):

    - ``now_monotonic()``: the current monotonic time in seconds
    - ``monotonic_age_sec(timestamp, now=None)``: the whole seconds since a ``now_monotonic()`` value, or -1 when it was never set
  - ``LocalTime(zone)``: the time zone context:

    - Current time: ``now``, ``now_iso``, ``today``, ``now_time``, ``utc_offset_min``, ``now_timestamp``, ``now_timestamp_int``, ``offset_datetime``, ``now_is_between``
    - Unix timestamps: ``timestamp_to_datetime``, ``timestamp_to_timestr``, ``timestamp_midnight``, ``timestamp_add_days``
    - Date-time strings with a ``strptime`` pattern: ``timestr_to_datetime``, ``timestr_to_timestamp``, ``timestr_marked_to_datetime``, ``timestr_marked_to_timestamp``
  - Conversions:

    - ``hhmm_to_time(hhmm)``, ``time_to_hhmm(value)``: HHMM integers
    - ``datetime_to_timestr(value)``: a date-time as ISO text
    - ``iso_to_datetime(raw)``: an ISO text as an aware date-time, or None
    - ``is_date_text(value)``: whether a value is a ``YYYY-MM-DD`` text
  - Ranges, truncation and differences:

    - ``time_is_between(value, start_time, end_time)``: test a clock time against a range, including ranges that cross midnight
    - ``trunc_to_day(value)``, ``trunc_to_quarthour(value)``: truncate a date-time
    - ``quarthour_age_sec(value)``: the seconds since the previous quarter hour
    - ``datetime_diff_sec(first, second)``: the difference of two date-times in whole seconds

Settings:

  - ``location.time_zone`` in the project configuration gives the project time zone, held by ``ProjectStore.local_time``.

Behavior:

  - Offsets are in minutes and timestamps are Unix seconds. Differences are whole seconds.
  - ``now_timestamp``, ``now_timestamp_int`` and ``timestamp_age_sec`` use the system clock, which can jump; use the monotonic clock for intervals and timeouts.
  - Ranges include their endpoints.
  - An ambiguous local time (the repeated hour when daylight saving ends) takes its first occurrence; the ``marked`` variants choose with a trailing letter.
  - Parsing raises ``ValueError`` when the text does not match the pattern.
  - Tests create a ``LocalTime`` with their own ``clock``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic
from time import time as unix_time
from typing import Any
from zoneinfo import ZoneInfo

# =============================================================================
# TIMESTAMPS
# =============================================================================
now_timestamp = unix_time
"""Return the current Unix timestamp in seconds, with a fraction (``float``), from the system clock."""


def now_timestamp_int() -> int:
  """Return the current Unix timestamp in whole seconds.

  Returns:
    int: Current Unix timestamp from the system clock.
  """
  return int(unix_time())


def utc_timestr_to_timestamp(text: str, pattern: str) -> float:
  """Parse a date-time string that is in UTC and return its Unix timestamp.

  Args:
    text: Date-time string.
    pattern: ``strptime`` pattern.

  Returns:
    float: Unix timestamp in seconds.

  Raises:
    ValueError: The text does not match the pattern.
  """
  return datetime.strptime(text, pattern).replace(tzinfo=UTC).timestamp()


def timestamp_age_sec(raw: Any, now: float | None = None) -> float | None:
  """Return the seconds elapsed since an ISO time.

  Args:
    raw: ISO 8601 text, for example ``state.get("last_updated")``; may be None.
    now: Unix time to measure against; the current time when None.

  Returns:
    float | None: Age in seconds, never negative; None when ``raw`` is absent or not an ISO time.
  """
  updated = iso_to_datetime(raw) if raw else None
  if updated is None:
    return None
  return max(0.0, (unix_time() if now is None else now) - updated.timestamp())


# =============================================================================
# MONOTONIC
# =============================================================================
now_monotonic = monotonic
"""Return the current value of the monotonic clock in seconds; it never goes back, so use it for intervals, timeouts and ages."""


def monotonic_age_sec(timestamp: float, now: float | None = None) -> int:
  """Return the whole seconds since a monotonic timestamp.

  Args:
    timestamp: Value of ``now_monotonic()``; 0 means it was never set.
    now: Monotonic time to measure against; the current one when None.

  Returns:
    int: Whole seconds since the timestamp, or -1 when it was never set.
  """
  if timestamp == 0:
    return -1
  return round((now_monotonic() if now is None else now) - timestamp)


# =============================================================================
# LOCAL TIME
# =============================================================================
def _now_utc() -> datetime:
  """Return the current UTC time.

  Returns:
    datetime: Current aware UTC time.
  """
  return datetime.now(UTC)


@dataclass(frozen=True)
class LocalTime:
  """Time zone context used by local-time calculations.

  Attributes:
    zone (ZoneInfo): IANA time zone used for local conversions.
    clock (Callable[[], datetime]): Source of the current aware time; tests replace it with a fixed time.
  """

  zone: ZoneInfo
  clock: Callable[[], datetime] = field(default=_now_utc, compare=False, repr=False)

  @classmethod
  def from_name(cls, name: str, clock: Callable[[], datetime] = _now_utc) -> LocalTime:
    """Create a local-time context from an IANA time zone name.

    Args:
      name: IANA time zone name, such as ``"Europe/Brussels"``.
      clock: Source of the current aware time.

    Returns:
      LocalTime: Context with the configured time zone.
    """
    return cls(ZoneInfo(name), clock)

  def now(self) -> datetime:
    """Return the current time in the configured time zone.

    Returns:
      datetime: Current aware time.
    """
    return self.clock().astimezone(self.zone)

  def now_iso(self) -> str:
    """Return the current time as ISO 8601 text with offset and whole seconds, as Home Assistant expects for a timestamp sensor.

    Returns:
      str: Text such as ``"2026-11-18T19:02:34+01:00"``.
    """
    return self.now().isoformat(timespec="seconds")

  def today(self) -> date:
    """Return the current local date.

    Returns:
      date: Current local date.
    """
    return self.now().date()

  def now_time(self) -> time:
    """Return the current local clock time.

    Returns:
      time: Current local time without zone.
    """
    return self.now().time()

  def utc_offset_min(self) -> int:
    """Return the current UTC offset in minutes, including the active daylight saving offset.

    Returns:
      int: Offset from UTC in minutes.
    """
    return int((self.now().utcoffset() or timedelta(0)).total_seconds() // 60)

  def now_timestamp(self) -> float:
    """Return the current Unix timestamp in seconds, with a fraction.

    Returns:
      float: Current Unix timestamp.
    """
    return self.clock().timestamp()

  def now_timestamp_int(self) -> int:
    """Return the current Unix timestamp in whole seconds.

    Returns:
      int: Current Unix timestamp.
    """
    return int(self.clock().timestamp())

  def offset_datetime(self, seconds: float = 0) -> datetime:
    """Return the current local time shifted by a number of seconds.

    Args:
      seconds: Offset in seconds; may be fractional.

    Returns:
      datetime: Shifted aware time.
    """
    return (self.clock() + timedelta(milliseconds=round(seconds * 1000))).astimezone(self.zone)

  def now_is_between(self, start_time: time, end_time: time) -> bool:
    """Return whether the current local time falls within a time range.

    Args:
      start_time: Range start.
      end_time: Range end; a range crossing midnight is supported.

    Returns:
      bool: True when the current local time falls within the range, endpoints included.
    """
    return time_is_between(self.now_time(), start_time, end_time)

  def timestamp_to_datetime(self, timestamp: float) -> datetime:
    """Convert a Unix timestamp to an aware date-time in the configured time zone.

    Args:
      timestamp: Unix timestamp in seconds.

    Returns:
      datetime: Aware local date-time.
    """
    return datetime.fromtimestamp(timestamp, self.zone)

  def timestamp_midnight(self, timestamp: float | None = None) -> int:
    """Return the Unix timestamp of the local midnight that starts the day of a timestamp.

    Args:
      timestamp: Unix timestamp in seconds; the current time when omitted.

    Returns:
      int: Unix timestamp in whole seconds of 00:00 local time on that day.
    """
    day = (self.now() if timestamp is None else self.timestamp_to_datetime(timestamp)).date()
    return int(datetime.combine(day, time.min, tzinfo=self.zone).timestamp())

  def timestamp_add_days(self, timestamp: float, days: int) -> int:
    """Return a Unix timestamp moved by calendar days, keeping the local clock time.

    A day with a daylight saving change is 23 or 25 hours long, so the result is not always ``days * 86400`` seconds away.

    Args:
      timestamp: Unix timestamp in seconds.
      days: Number of calendar days to add; negative goes back.

    Returns:
      int: Unix timestamp in whole seconds.
    """
    local = self.timestamp_to_datetime(timestamp)
    return int(datetime.combine(local.date() + timedelta(days=days), local.time(), tzinfo=self.zone).timestamp())

  def timestamp_to_timestr(self, timestamp: float) -> str:
    """Convert a Unix timestamp to an ISO date-time string in the configured time zone.

    Args:
      timestamp: Unix timestamp in seconds.

    Returns:
      str: ISO date-time string.
    """
    return self.timestamp_to_datetime(timestamp).isoformat()

  def timestr_to_datetime(self, text: str, pattern: str) -> datetime:
    """Parse a date-time string in the configured time zone.

    An ambiguous local time (the repeated hour when daylight saving ends) resolves to its first occurrence.

    Args:
      text: Date-time string.
      pattern: ``strptime`` pattern.

    Returns:
      datetime: Aware local date-time.

    Raises:
      ValueError: The text does not match the pattern.
    """
    return datetime.strptime(text, pattern).replace(tzinfo=self.zone)

  def timestr_to_timestamp(self, text: str, pattern: str) -> float:
    """Parse a date-time string in the configured time zone and return its Unix timestamp.

    Args:
      text: Date-time string.
      pattern: ``strptime`` pattern.

    Returns:
      float: Unix timestamp in seconds.

    Raises:
      ValueError: The text does not match the pattern.
    """
    return self.timestr_to_datetime(text, pattern).timestamp()

  def timestr_marked_to_datetime(self, text: str, pattern: str, marks: tuple[str, str]) -> datetime:
    """Parse a date-time string that ends with a letter choosing between the two occurrences of an ambiguous local time.

    Args:
      text: Date-time string followed by one mark letter.
      pattern: ``strptime`` pattern for the text without the mark.
      marks: Letters for the first and the second occurrence, for example ``("S", "W")``.

    Returns:
      datetime: Aware local date-time.

    Raises:
      ValueError: The text does not match the pattern, or ends with a letter not in ``marks``.
    """
    body, mark = text[:-1], text[-1:]
    if mark not in marks:
      raise ValueError(f"Expected one of {marks} at the end of the text, got {mark!r}")
    return datetime.strptime(body, pattern).replace(tzinfo=self.zone, fold=marks.index(mark))

  def timestr_marked_to_timestamp(self, text: str, pattern: str, marks: tuple[str, str]) -> float:
    """Parse a date-time string ending with a mark letter and return its Unix timestamp.

    Args:
      text: Date-time string followed by one mark letter.
      pattern: ``strptime`` pattern for the text without the mark.
      marks: Letters for the first and the second occurrence, for example ``("S", "W")``.

    Returns:
      float: Unix timestamp in seconds.

    Raises:
      ValueError: The text does not match the pattern, or ends with a letter not in ``marks``.
    """
    return self.timestr_marked_to_datetime(text, pattern, marks).timestamp()


# =============================================================================
# CONVERSIONS
# =============================================================================
def hhmm_to_time(hhmm: int) -> time:
  """Convert an HHMM integer to a time.

  Args:
    hhmm: Four-digit hour and minute value, such as ``1830``.

  Returns:
    time: Parsed time.

  Raises:
    ValueError: The hours or minutes are invalid.
  """
  hour, minute = divmod(hhmm, 100)
  if not (0 <= hour <= 23 and 0 <= minute <= 59):
    raise ValueError(f"Invalid HHMM value: {hhmm}")
  return time(hour, minute)


def time_to_hhmm(value: time) -> int:
  """Convert a time to an HHMM integer.

  Args:
    value: Time to convert.

  Returns:
    int: HHMM integer.
  """
  return value.hour * 100 + value.minute


def datetime_to_timestr(value: datetime, timespec: str = "milliseconds") -> str:
  """Convert a date-time to ISO 8601 text with its UTC offset.

  Args:
    value: Date-time to convert, normally aware.
    timespec: Precision of the time part: ``seconds``, ``milliseconds`` or ``microseconds``.

  Returns:
    str: Text such as ``"2025-06-21T22:04:29.299+02:00"``.
  """
  return value.isoformat(timespec=timespec)


def iso_to_datetime(raw: Any) -> datetime | None:
  """Return the timezone-aware time of an ISO text, or None when it is not one.

  Args:
    raw: ISO 8601 text; a trailing ``Z`` is accepted.

  Returns:
    datetime | None: The parsed time; a time without offset is taken as UTC.
  """
  try:
    parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
  except ValueError:
    return None
  return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def is_date_text(value: Any) -> bool:
  """Return whether a value is a valid date text ``YYYY-MM-DD``.

  Args:
    value: Value to test.

  Returns:
    bool: True when the value is such a text.
  """
  if not isinstance(value, str) or len(value) != 10:
    return False
  try:
    date.fromisoformat(value)
  except ValueError:
    return False
  return True


# =============================================================================
# RANGES, TRUNCATION AND DIFFERENCES
# =============================================================================
def time_is_between(value: time, start_time: time, end_time: time) -> bool:
  """Return whether a clock time falls within a time range, endpoints included.

  Args:
    value: Time to test.
    start_time: Range start.
    end_time: Range end; a range crossing midnight is supported.

  Returns:
    bool: True when ``value`` falls within the range.
  """
  if start_time <= end_time:
    return start_time <= value <= end_time
  return value >= start_time or value <= end_time


def trunc_to_day(value: datetime) -> datetime:
  """Truncate a date-time to the start of its day.

  Args:
    value: Date-time to truncate.

  Returns:
    datetime: Date-time at 00:00:00 on the same day.
  """
  return value.replace(hour=0, minute=0, second=0, microsecond=0)


def trunc_to_quarthour(value: datetime) -> datetime:
  """Truncate a date-time to the previous fifteen-minute boundary.

  Args:
    value: Date-time to truncate.

  Returns:
    datetime: Date-time at the previous quarter-hour boundary.
  """
  return value.replace(minute=value.minute // 15 * 15, second=0, microsecond=0)


def quarthour_age_sec(value: datetime) -> int:
  """Return the seconds elapsed since the previous fifteen-minute boundary.

  Args:
    value: Date-time to inspect.

  Returns:
    int: Elapsed whole seconds.
  """
  return datetime_diff_sec(trunc_to_quarthour(value), value)


def datetime_diff_sec(first: datetime, second: datetime) -> int:
  """Return the difference between two aware date-times in whole seconds.

  Args:
    first: Start date-time.
    second: End date-time.

  Returns:
    int: ``second - first`` in whole seconds, truncated toward zero.
  """
  return int(second.timestamp() - first.timestamp())
