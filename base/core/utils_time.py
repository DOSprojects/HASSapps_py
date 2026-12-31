"""Utils time: timezone-aware time utilities for application code.

``LocalTime`` wraps one IANA time zone, so every function that needs "now" or a local date uses the context instead of a global time zone.

Public API:

  - Current time: ``LocalTime.now``, ``iso``, ``today``, ``time``, ``offset``, ``timestamp_int`` and ``offset_dt``; ``now_tstamp`` for code without a context.
  - Ranges: ``dt_is_between`` and ``LocalTime.now_is_between`` test a clock time against a range, including ranges that cross midnight.
  - Conversions:

    - HHMM integers: ``hhmm_to_time``, ``dt_to_hhmm``
    - Unix timestamps: ``LocalTime.tstamp_to_dt``, ``tstamp_to_timestr``
    - Date-time strings with a ``strptime`` pattern: ``LocalTime.timestr_to_dt``, ``timestr_to_tstamp``, ``timestr_marked_to_dt``, ``timestr_marked_to_tstamp``, ``utc_timestr_to_tstamp``
    - ISO text: ``dt_to_timestr``, ``parse_iso_time``, ``parse_timestamp``, ``is_date_text``
  - Age: ``iso_time_age_sec`` gives the seconds elapsed since an ISO time, for example the ``last_updated`` of an entity state.
  - Truncation and differences: ``trunc_to_day``, ``trunc_to_quarthour``, ``quarthour_diff_sec``, ``date_diff_sec`` and ``days_before``.
  - Timestamp days: ``LocalTime.tstamp_midnight`` gives the local midnight of a day and ``tstamp_add_days`` moves a timestamp by calendar days.

Settings:

  - ``location.time_zone`` in the project configuration gives the project time zone, held by ``ProjectStore.local_time``.

Behavior:

  - Offsets are in minutes and timestamps are Unix seconds. Differences are whole seconds.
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
from typing import Any
from zoneinfo import ZoneInfo

# OWN MODULES
from core.utils import parse_float


# =============================================================================
# LOCAL TIME CONTEXT
# =============================================================================
def _now_utc() -> datetime:
  """Return the current UTC time.

  Returns:
    datetime: Current aware UTC time.
  """
  return datetime.now(UTC)


def now_tstamp() -> int:
  """Return the current Unix timestamp in whole seconds.

  Returns:
    int: Current Unix timestamp from the system clock.
  """
  return int(_now_utc().timestamp())


# =============================================================================
# LOCAL TIME CONTEXT CLASS
# =============================================================================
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

  def iso(self) -> str:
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

  def time(self) -> time:
    """Return the current local clock time.

    Returns:
      time: Current local time without zone.
    """
    return self.now().time()

  def offset(self) -> int:
    """Return the current UTC offset in minutes, including the active daylight saving offset.

    Returns:
      int: Offset from UTC in minutes.
    """
    return int((self.now().utcoffset() or timedelta(0)).total_seconds() // 60)

  def timestamp_int(self) -> int:
    """Return the current Unix timestamp in whole seconds.

    Returns:
      int: Current Unix timestamp.
    """
    return int(self.clock().timestamp())

  def offset_dt(self, seconds: float = 0) -> datetime:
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
    return dt_is_between(self.time(), start_time, end_time)

  def tstamp_to_dt(self, timestamp: float) -> datetime:
    """Convert a Unix timestamp to an aware date-time in the configured time zone.

    Args:
      timestamp: Unix timestamp in seconds.

    Returns:
      datetime: Aware local date-time.
    """
    return datetime.fromtimestamp(timestamp, self.zone)

  def tstamp_midnight(self, timestamp: float | None = None) -> int:
    """Return the Unix timestamp of the local midnight that starts the day of a timestamp.

    Args:
      timestamp: Unix timestamp in seconds; the current time when omitted.

    Returns:
      int: Unix timestamp in whole seconds of 00:00 local time on that day.
    """
    day = (self.now() if timestamp is None else self.tstamp_to_dt(timestamp)).date()
    return int(datetime.combine(day, time.min, tzinfo=self.zone).timestamp())

  def tstamp_add_days(self, timestamp: float, days: int) -> int:
    """Return a Unix timestamp moved by calendar days, keeping the local clock time.

    A day with a daylight saving change is 23 or 25 hours long, so the result is not always ``days * 86400`` seconds away.

    Args:
      timestamp: Unix timestamp in seconds.
      days: Number of calendar days to add; negative goes back.

    Returns:
      int: Unix timestamp in whole seconds.
    """
    local = self.tstamp_to_dt(timestamp)
    return int(datetime.combine(local.date() + timedelta(days=days), local.time(), tzinfo=self.zone).timestamp())

  def tstamp_to_timestr(self, timestamp: float) -> str:
    """Convert a Unix timestamp to an ISO date-time string in the configured time zone.

    Args:
      timestamp: Unix timestamp in seconds.

    Returns:
      str: ISO date-time string.
    """
    return self.tstamp_to_dt(timestamp).isoformat()

  def timestr_to_dt(self, text: str, pattern: str) -> datetime:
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

  def timestr_to_tstamp(self, text: str, pattern: str) -> float:
    """Parse a date-time string in the configured time zone and return its Unix timestamp.

    Args:
      text: Date-time string.
      pattern: ``strptime`` pattern.

    Returns:
      float: Unix timestamp in seconds.

    Raises:
      ValueError: The text does not match the pattern.
    """
    return self.timestr_to_dt(text, pattern).timestamp()

  def timestr_marked_to_dt(self, text: str, pattern: str, marks: tuple[str, str]) -> datetime:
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

  def timestr_marked_to_tstamp(self, text: str, pattern: str, marks: tuple[str, str]) -> float:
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
    return self.timestr_marked_to_dt(text, pattern, marks).timestamp()


# =============================================================================
# RANGES AND CONVERSIONS
# =============================================================================
def dt_is_between(value: time, start_time: time, end_time: time) -> bool:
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


def dt_to_hhmm(value: time) -> int:
  """Convert a time to an HHMM integer.

  Args:
    value: Time to convert.

  Returns:
    int: HHMM integer.
  """
  return value.hour * 100 + value.minute


def dt_to_timestr(value: datetime, timespec: str = "milliseconds") -> str:
  """Convert a date-time to ISO 8601 text with its UTC offset.

  Args:
    value: Date-time to convert, normally aware.
    timespec: Precision of the time part: ``seconds``, ``milliseconds`` or ``microseconds``.

  Returns:
    str: Text such as ``"2025-06-21T22:04:29.299+02:00"``.
  """
  return value.isoformat(timespec=timespec)


def utc_timestr_to_tstamp(text: str, pattern: str) -> float:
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


# =============================================================================
# TRUNCATION AND DIFFERENCES
# =============================================================================
def trunc_to_day(value: datetime) -> datetime:
  """Truncate a date-time to the start of its day.

  Args:
    value: Date-time to truncate.

  Returns:
    datetime: Date-time at 00:00:00 on the same day.
  """
  return value.replace(hour=0, minute=0, second=0, microsecond=0)


def days_before(value: datetime, days: int) -> datetime:
  """Return the time ``days`` calendar days before ``value``, keeping the wall-clock time.

  An ambiguous local time (the repeated hour when daylight saving ends) takes its first occurrence and a nonexistent one (the skipped hour)
  moves one hour later.

  Args:
    value: Aware date-time.
    days: Number of calendar days to go back.

  Returns:
    datetime: Aware date-time in the same zone.
  """
  local = (value - timedelta(days=days)).replace(fold=0)
  return local.astimezone(UTC).astimezone(value.tzinfo)


def trunc_to_quarthour(value: datetime) -> datetime:
  """Truncate a date-time to the previous fifteen-minute boundary.

  Args:
    value: Date-time to truncate.

  Returns:
    datetime: Date-time at the previous quarter-hour boundary.
  """
  return value.replace(minute=value.minute // 15 * 15, second=0, microsecond=0)


def quarthour_diff_sec(value: datetime) -> int:
  """Return the seconds elapsed since the previous fifteen-minute boundary.

  Args:
    value: Date-time to inspect.

  Returns:
    int: Elapsed whole seconds.
  """
  return date_diff_sec(trunc_to_quarthour(value), value)


def date_diff_sec(first: datetime, second: datetime) -> int:
  """Return the difference between two aware date-times in whole seconds.

  Args:
    first: Start date-time.
    second: End date-time.

  Returns:
    int: ``second - first`` in whole seconds, truncated toward zero.
  """
  return int(second.timestamp() - first.timestamp())


def parse_iso_time(raw: Any) -> datetime | None:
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


def parse_timestamp(text: str) -> float | None:
  """Return Unix time from a text, or None: a plain number is taken as seconds, otherwise an ISO time is parsed.

  Args:
    text: Number of seconds or ISO 8601 text.

  Returns:
    float | None: Unix time in seconds, or None when the text is neither.
  """
  number = parse_float(text)
  if number is not None:
    return number
  parsed = parse_iso_time(text)
  return None if parsed is None else parsed.timestamp()


def iso_time_age_sec(raw: Any, now: float | None = None) -> float | None:
  """Return the seconds elapsed since an ISO time.

  Args:
    raw: ISO 8601 text, for example ``state.get("last_updated")``; may be None.
    now: Unix time to measure against; the current time when None.

  Returns:
    float | None: Age in seconds, never negative; None when ``raw`` is absent or not an ISO time.
  """
  updated = parse_iso_time(raw) if raw else None
  if updated is None:
    return None
  return max(0.0, (_now_utc().timestamp() if now is None else now) - updated.timestamp())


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
