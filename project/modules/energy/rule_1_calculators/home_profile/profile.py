"""Profile: the household consumption profile, the expected home power for each hour of the week.

Public API:

  - ``ConsumptionProfile``: collects power samples:

    - ``add(moment, power)``: add one power sample; a sample that is None or not finite is skipped
    - ``expected(moment)``: the expected power in kW for the weekday and hour of the moment, None when that slot has no data
    - ``to_state()``: the profile as a JSON-compatible mapping
    - ``load_state(state)``: restore the profile from ``to_state`` output

Behavior:

  - When an hour ends the hour mean is folded into the slot of its weekday and hour.
    A slot is a running mean over at most ``weeks`` weeks, so the profile follows changes in the household slowly.
  - An hour with fewer than ``min_samples`` samples, for example after a restart, is dropped instead of skewing the slot.
  - The profile holds plain data: ``to_state`` returns a JSON-compatible mapping and ``load_state`` restores it,
    ignoring a mapping that is not valid. Storing it is up to the caller.
  - Powers are kW and times are local.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any, ClassVar

# OWN MODULES
from core.utils import is_number


# =============================================================================
# CLASSES
# =============================================================================
class ConsumptionProfile:
  """Expected power per weekday and hour.

  Attributes:
    _SLOTS: Number of weekday-hour slots in the profile.
    _STATE_VERSION: Serialized profile schema version.
    weeks: Maximum number of weekly observations averaged per slot.
    min_samples: Minimum samples required to commit a completed hour.
    values: Running mean power in kW for each weekday-hour slot.
    counts: Number of committed weeks represented by each slot.
    _hour: Internal. Date and hour currently collecting samples.
    _sum: Internal. Sum of samples in the current hour, in kW.
    _samples: Internal. Number of samples collected in the current hour.
  """

  def __init__(self, weeks: int = 8, min_samples: int = 30) -> None:
    """Create an empty profile.

    Args:
      weeks: Most weeks a slot averages over.
      min_samples: Fewest samples an hour needs to be counted.
    """
    self.weeks = weeks
    self.min_samples = min_samples
    self.values = [0.0] * self._SLOTS
    self.counts = [0] * self._SLOTS
    self._hour: tuple[date, int] | None = None
    self._sum = 0.0
    self._samples = 0

  _SLOTS: ClassVar[int] = 7 * 24
  _STATE_VERSION: ClassVar[int] = 1

  def add(self, moment: datetime, power: float | None) -> bool:
    """Add one power sample; a sample that is None or not finite is skipped.

    Args:
      moment: Local time of the sample.
      power: Home power in kW.

    Returns:
      bool: True when the sample started a new hour and the previous hour was folded into the profile, so the state changed.
    """
    hour = (moment.date(), moment.hour)
    committed = False
    if hour != self._hour:
      committed = self._commit()
      self._hour, self._sum, self._samples = hour, 0.0, 0
    if power is not None and math.isfinite(power):
      self._sum += power
      self._samples += 1
    return committed

  def _commit(self) -> bool:
    """Fold the finished hour into its slot; False when there is no hour or it has too few samples.

    Returns:
      bool: True when a completed hour was committed to the profile.
    """
    if self._hour is None or self._samples < self.min_samples:
      return False
    slot = self._hour[0].weekday() * 24 + self._hour[1]
    count = min(self.counts[slot] + 1, self.weeks)
    self.values[slot] += (self._sum / self._samples - self.values[slot]) / count
    self.counts[slot] = count
    return True

  def expected(self, moment: datetime) -> float | None:
    """Return the expected power in kW for the weekday and hour of the moment, None when that slot has no data.

    Args:
      moment: Local date and time whose weekday-hour slot is queried.

    Returns:
      float | None: Expected power in kW, or None when the slot has no data.
    """
    slot = moment.weekday() * 24 + moment.hour
    return self.values[slot] if self.counts[slot] else None

  def to_state(self) -> dict[str, Any]:
    """Return the profile as a JSON-compatible mapping.

    Returns:
      dict[str, Any]: Version, weeks and the value and count per slot.
    """
    slots = [[round(value, 4), count] for value, count in zip(self.values, self.counts, strict=True)]
    return {"version": self._STATE_VERSION, "weeks": self.weeks, "slots": slots}

  def load_state(self, state: Any) -> bool:
    """Restore the profile from ``to_state`` output.

    Args:
      state: Stored mapping.

    Returns:
      bool: True when restored; False when the mapping is not valid, in which case the profile is left as it was.
    """
    slots = state.get("slots") if isinstance(state, Mapping) and state.get("version") == self._STATE_VERSION else None
    if not isinstance(slots, list) or len(slots) != self._SLOTS:
      return False
    values: list[float] = []
    counts: list[int] = []
    for item in slots:
      if not (isinstance(item, list) and len(item) == 2):
        return False
      value, count = item
      if not is_number(value):
        return False
      if not is_number(count, integer=True, minimum=0, maximum=self.weeks):
        return False
      values.append(float(value))
      counts.append(count)
    self.values, self.counts = values, counts
    return True
