"""Week profile: the expected value and its spread for each hour of the week.

Public API:

  - ``WeekProfile(weeks)``: the profile of one sensor:

    - ``add_hour(start, mean)``: fold the mean of a completed hour into the slot of its weekday and hour
    - ``expected(moment)``: the mean in the unit of the sensor for the weekday and hour of the moment, None when that slot has no data
    - ``deviation(moment)``: the standard deviation of that slot, None when that slot has no data
    - ``filled()``: the slots that hold data
    - ``to_state()``: the profile as a JSON-compatible mapping
    - ``load_state(state)``: restore the profile from ``to_state`` output

Behavior:

  - A slot is a running mean and variance over at most ``weeks`` weeks, so the profile follows changes slowly.
  - The deviation is the spread of the hour means between weeks; it is 0 while the slot holds one week.
  - The profile holds plain data. Storing it is up to the caller. ``load_state`` ignores a mapping that is not valid,
    and lowers a stored count above ``weeks`` to ``weeks``.
  - Times are local.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from typing import Any, ClassVar

# OWN MODULES
from core.utils import is_number


# =============================================================================
# CLASSES
# =============================================================================
class WeekProfile:
  """Expected value per weekday and hour.

  Attributes:
    _SLOTS: Number of weekday-hour slots in the profile.
    weeks: Maximum number of weekly observations averaged per slot.
    values: Running mean for each weekday-hour slot.
    variances: Running variance for each weekday-hour slot.
    counts: Number of weeks represented by each slot.
  """

  _SLOTS: ClassVar[int] = 7 * 24

  def __init__(self, weeks: int) -> None:
    """Create an empty profile.

    Args:
      weeks: Most weeks a slot averages over.
    """
    self.weeks = weeks
    self.values = [0.0] * self._SLOTS
    self.variances = [0.0] * self._SLOTS
    self.counts = [0] * self._SLOTS

  def add_hour(self, start: datetime, mean: float) -> None:
    """Fold the mean of a completed hour into its slot.

    Args:
      start: Local start of the hour.
      mean: Mean value of that hour.
    """
    slot = self._slot(start)
    count = min(self.counts[slot] + 1, self.weeks)
    delta = mean - self.values[slot]
    self.values[slot] += delta / count
    self.variances[slot] = (1 - 1 / count) * (self.variances[slot] + delta * delta / count)
    self.counts[slot] = count

  def expected(self, moment: datetime) -> float | None:
    """Return the mean for the weekday and hour of the moment.

    Args:
      moment: Local date and time whose weekday-hour slot is queried.

    Returns:
      float | None: The mean, or None when the slot has no data.
    """
    slot = self._slot(moment)
    return self.values[slot] if self.counts[slot] else None

  def deviation(self, moment: datetime) -> float | None:
    """Return the standard deviation for the weekday and hour of the moment.

    Args:
      moment: Local date and time whose weekday-hour slot is queried.

    Returns:
      float | None: The standard deviation, 0 while the slot holds one week, or None when the slot has no data.
    """
    slot = self._slot(moment)
    return math.sqrt(self.variances[slot]) if self.counts[slot] else None

  def filled(self) -> list[dict[str, Any]]:
    """Return the slots that hold data.

    Returns:
      list[dict[str, Any]]: For each such slot the ``weekday`` (0 is Monday), ``hour``, ``mean``, ``deviation`` and ``count``.
    """
    return [
      {"weekday": slot // 24, "hour": slot % 24, "mean": round(self.values[slot], 4), "deviation": round(math.sqrt(self.variances[slot]), 4), "count": self.counts[slot]}
      for slot in range(self._SLOTS)
      if self.counts[slot]
    ]

  def to_state(self) -> dict[str, Any]:
    """Return the profile as a JSON-compatible mapping.

    Returns:
      dict[str, Any]: The weeks and the mean, standard deviation and count per slot.
    """
    slots = [[round(value, 4), round(math.sqrt(variance), 4), count] for value, variance, count in zip(self.values, self.variances, self.counts, strict=True)]
    return {"weeks": self.weeks, "slots": slots}

  def load_state(self, state: Any) -> bool:
    """Restore the profile from ``to_state`` output.

    Args:
      state: Stored mapping.

    Returns:
      bool: True when restored; False when the mapping is not valid, in which case the profile is left as it was.
    """
    slots = state.get("slots") if isinstance(state, Mapping) else None
    if not isinstance(slots, list) or len(slots) != self._SLOTS:
      return False
    values: list[float] = []
    variances: list[float] = []
    counts: list[int] = []
    for item in slots:
      if not (isinstance(item, list) and len(item) == 3):
        return False
      value, deviation, count = item
      if not is_number(value) or not is_number(deviation, minimum=0) or not is_number(count, integer=True, minimum=0):
        return False
      values.append(float(value))
      variances.append(float(deviation) ** 2)
      counts.append(min(count, self.weeks))
    self.values, self.variances, self.counts = values, variances, counts
    return True

  @staticmethod
  def _slot(moment: datetime) -> int:
    """Return the slot index of a local time."""
    return moment.weekday() * 24 + moment.hour
