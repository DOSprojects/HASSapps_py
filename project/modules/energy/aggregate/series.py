"""Series: turn the readings of a sensor into amounts per hour and per day.

Public API:

  - ``interval_amount(previous, current, cumulative, seconds)``: the amount that one reading adds over an interval
  - ``Series(min_samples, day)``: collects the intervals of one sensor:

    - ``add(moment, seconds, amount)``: add one interval; return the hours and days that this interval completed
    - ``state()``: the hour and day in progress

Behavior:

  - An amount is the quantity that was used in an interval: the difference of a cumulative meter (kWh, m3),
    or a reading (kW, L/min) times the interval time in hours.
  - A meter that drops restarts from 0, so a daily meter at midnight or a replaced meter does not give a negative amount.
  - A completed period is a mapping with ``start`` (local start of the period), ``amount``, ``seconds`` (the time that the intervals cover)
    and ``mean`` (the amount per hour over the covered time).
  - An hour with fewer than ``min_samples`` intervals, for example after a restart, is dropped instead of skewing the result.
  - A day is the sum of its completed hours, so the hours and the day cannot disagree. It completes when the next day starts.
  - An interval without an amount is a gap: it adds nothing and its time is not counted as covered.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from datetime import date, datetime
from typing import Any

# =============================================================================
# FUNCTIONS
# =============================================================================


def interval_amount(previous: float | None, current: float | None, cumulative: bool, seconds: float) -> float | None:
  """Return the amount that one reading adds over an interval.

  Args:
    previous: Reading at the start of the interval; only needed for a cumulative meter.
    current: Reading at the end of the interval.
    cumulative: True for a meter that only grows, false for a reading.
    seconds: Length of the interval.

  Returns:
    float | None: The amount, or None when a needed reading is missing.
  """
  if current is None:
    return None
  if not cumulative:
    return current * seconds / 3600
  if previous is None:
    return None
  return current - previous if current >= previous else current


# =============================================================================
# CLASSES
# =============================================================================
class Series:
  """Collect the intervals of one sensor into completed hours and days.

  Attributes:
    min_samples: Fewest intervals an hour needs to be counted.
    day: True when completed hours are also summed into days.
    _start: Internal. Local start of the hour that collects intervals.
    _amount: Internal. Amount of the current hour.
    _seconds: Internal. Time covered by the intervals of the current hour.
    _samples: Internal. Number of intervals of the current hour.
    _day_amount: Internal. Amount of the completed hours of the current day.
    _day_seconds: Internal. Time covered by the completed hours of the current day.
    _day_date: Internal. Date of the day that the completed hours belong to.
  """

  def __init__(self, min_samples: int, day: bool = False) -> None:
    """Create an empty series.

    Args:
      min_samples: Fewest intervals an hour needs to be counted.
      day: Also complete days.
    """
    self.min_samples = min_samples
    self.day = day
    self._start: datetime | None = None
    self._amount = 0.0
    self._seconds = 0.0
    self._samples = 0
    self._day_amount = 0.0
    self._day_seconds = 0.0
    self._day_date: date | None = None

  def add(self, moment: datetime, seconds: float, amount: float | None) -> list[tuple[str, dict[str, Any]]]:
    """Add one interval that ends at the moment, and return the periods that it completed.

    Args:
      moment: Local time at the end of the interval.
      seconds: Length of the interval.
      amount: Amount of the interval, None for a gap.

    Returns:
      list[tuple[str, dict[str, Any]]]: The completed periods in order, each as ``("hour", record)`` or ``("day", record)``.
    """
    start = moment.replace(minute=0, second=0, microsecond=0)
    done: list[tuple[str, dict[str, Any]]] = []
    if start != self._start:
      if self._start is not None:
        done = self._finish(start)
      self._start, self._amount, self._seconds, self._samples = start, 0.0, 0.0, 0
    if amount is not None and seconds > 0:
      self._amount += amount
      self._seconds += seconds
      self._samples += 1
    return done

  def state(self) -> dict[str, Any]:
    """Return the hour and day in progress.

    Returns:
      dict[str, Any]: The start of the hour, its amount, covered seconds and intervals, and the amount and seconds of the completed hours of the day.
    """
    return {
      "hour_start": self._start,
      "hour_amount": self._amount,
      "hour_seconds": self._seconds,
      "hour_samples": self._samples,
      "day_amount": self._day_amount,
      "day_seconds": self._day_seconds,
    }

  def _finish(self, next_start: datetime) -> list[tuple[str, dict[str, Any]]]:
    """Complete the current hour, and the day when the next hour starts a new date.

    Args:
      next_start: Start of the hour that follows.

    Returns:
      list[tuple[str, dict[str, Any]]]: The completed periods.
    """
    done: list[tuple[str, dict[str, Any]]] = []
    assert self._start is not None
    if self._samples >= self.min_samples and self._seconds > 0:
      done.append(("hour", self._record(self._start, self._amount, self._seconds)))
      if self.day:
        self._day_date = self._start.date()
        self._day_amount += self._amount
        self._day_seconds += self._seconds
    if self.day and next_start.date() != self._start.date():
      if self._day_seconds > 0 and self._day_date is not None:
        done.append(("day", self._record(self._start.replace(hour=0), self._day_amount, self._day_seconds)))
      self._day_amount = self._day_seconds = 0.0
      self._day_date = None
    return done

  @staticmethod
  def _record(start: datetime, amount: float, seconds: float) -> dict[str, Any]:
    """Return the record of a completed period."""
    return {"start": start, "amount": amount, "seconds": seconds, "mean": amount * 3600 / seconds}
