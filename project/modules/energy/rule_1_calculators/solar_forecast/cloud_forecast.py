"""Cloud forecast: PV production forecast from a cloud forecast.

Public API:

  - ``ClearSky``: the type of the cloud-free power function: Unix timestamp in seconds to kW.
  - ``CloudFactor``: the type of the cloud attenuation function: cloud cover in percent to a factor from 0 to 1.
  - ``SolarForecast(clear_sky, cloud_factor, max_age=6 * 3600)``: turns a cloud forecast into PV power:

    - ``update(payload, received)``: replace the forecast; an invalid payload leaves the current forecast untouched
    - ``is_current(now)``: whether a forecast exists and is not stale
    - ``power_at(moment, now=None)``: the power in kW of the slot that holds a moment
    - ``energy(start, end, now)``: the energy in kWh between two moments; None unless the forecast covers the whole span
    - ``slots(first, end)``: the rounded powers of the slots that start in a span, as ``start``, ``step`` and ``kw``
    - ``as_dict()``: the extent of the forecast as plain data (``start``, ``step``, ``slots``, ``received``), for the result log

  Payload of ``SolarForecast.update``:

  - ``start``: Unix timestamp in seconds of the first slot.
  - ``step``: slot length in seconds, from 60 to 86400 (default 3600).
  - ``clouds``: mean cloud cover in percent (0 to 100) for each slot, at most ``self._MAX_SLOTS`` values.

Behavior:

  - The energy code does no weather I/O: a weather app delivers the clouds,
    normally through a named event.
  - The forecast knows neither the panels nor the topology. The cloud-free power and the cloud attenuation are inputs,
    like the clouds; the ``solar_forecast`` rule supplies them.
  - Each slot gets ``clear_sky * cloud_factor(cloud)``, evaluated in the middle of the slot.
  - A forecast older than ``max_age`` seconds counts as stale and reads as unknown.
  - An invalid payload is rejected and the current forecast stays.
  - Powers are kW, energies kWh and times Unix seconds.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any, ClassVar, cast

# OWN MODULES
from core.utils import is_number

# =============================================================================
# TYPES
# =============================================================================
ClearSky = Callable[[int], float]
"""Cloud-free PV power in kW at a Unix timestamp in seconds."""
CloudFactor = Callable[[float], float]
"""Fraction of the cloud-free power that remains at a cloud cover in percent."""


# =============================================================================
# SOLAR FORECAST CLASS
# =============================================================================
class SolarForecast:
  """Latest PV forecast as equal slots.

  Attributes:
    clear_sky: Callable returning cloud-free PV power in kW for a timestamp.
    cloud_factor: Callable returning the remaining fraction of that power for a cloud cover in percent.
    max_age: Maximum forecast age in seconds.
    _start: Internal. Unix timestamp at the start of the forecast.
    _step: Internal. Forecast slot length in seconds.
    _kw: Internal. Forecast power in kW for each slot.
    _received: Internal. Unix timestamp when the forecast was received.
    _MAX_SLOTS: Maximum number of cloud slots accepted in one payload.
    _MIN_STEP: Minimum forecast slot length in seconds.
    _MAX_STEP: Maximum forecast slot length in seconds.
    _DEFAULT_STEP: Default forecast slot length in seconds.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _MAX_SLOTS: ClassVar[int] = 400
  _MIN_STEP: ClassVar[int] = 60
  _MAX_STEP: ClassVar[int] = 86400
  _DEFAULT_STEP: ClassVar[int] = 3600

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, clear_sky: ClearSky, cloud_factor: CloudFactor, max_age: int = 6 * 3600) -> None:
    """Create an empty forecast.

    Args:
      clear_sky: Cloud-free PV power in kW at a Unix timestamp in seconds.
      cloud_factor: Fraction of the cloud-free power that remains at a cloud cover in percent.
      max_age: Seconds after which the forecast is stale.
    """
    self.clear_sky = clear_sky
    self.cloud_factor = cloud_factor
    self.max_age = max_age
    self._start = 0
    self._step = self._DEFAULT_STEP
    self._kw: list[float] = []
    self._received = 0

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def update(self, payload: Mapping[str, Any], received: int) -> None:
    """Replace the forecast. An invalid payload leaves the current forecast untouched.

    Args:
      payload: Clouds following the payload contract of this module.
      received: Unix timestamp in seconds of the moment the forecast arrived.

    Raises:
      ValueError: The payload breaks the contract; the message names the first problem.
    """
    start, step, clouds = payload.get("start"), payload.get("step", self._DEFAULT_STEP), payload.get("clouds")
    if not is_number(start, minimum=0):
      raise ValueError("solar forecast start must be a Unix timestamp in seconds")
    if not is_number(step, integer=True, minimum=self._MIN_STEP, maximum=self._MAX_STEP):
      raise ValueError(f"solar forecast step must be an integer from {self._MIN_STEP} to {self._MAX_STEP} seconds")
    if not isinstance(clouds, (list, tuple)) or not 0 < len(clouds) <= self._MAX_SLOTS:
      raise ValueError(f"solar forecast clouds must be a list of 1 to {self._MAX_SLOTS} values")
    if not all(is_number(value, minimum=0, maximum=100) for value in clouds):
      raise ValueError("solar forecast clouds must be percentages from 0 to 100")
    first = int(cast(float, start))
    kw = [max(0.0, self.clear_sky(first + index * step + step // 2)) * self.cloud_factor(cloud) for index, cloud in enumerate(clouds)]
    if not all(math.isfinite(value) for value in kw):
      raise ValueError("solar forecast clear_sky gave a value that is not finite")
    self._start, self._step, self._kw, self._received = first, step, kw, received

  def is_current(self, now: int) -> bool:
    """Return True when a forecast exists and is not older than ``max_age``.

    Args:
      now: Current Unix timestamp in seconds.

    Returns:
      bool: True when the forecast is current.
    """
    return bool(self._kw) and now - self._received <= self.max_age

  def power_at(self, moment: int, now: int | None = None) -> float | None:
    """Return the forecast power in kW of the slot holding the moment, None when stale or outside the forecast.

    Args:
      moment: Unix timestamp in seconds.
      now: Unix timestamp in seconds used for staleness; defaults to ``moment``.

    Returns:
      float | None: Power in kW, or None when the forecast is stale or does not cover the moment.
    """
    if not self.is_current(moment if now is None else now):
      return None
    index = (moment - self._start) // self._step
    return self._kw[index] if 0 <= index < len(self._kw) else None

  def energy(self, start: int, end: int, now: int) -> float | None:
    """Return the forecast energy in kWh between two moments, None when stale or when the forecast does not cover the whole span.

    Args:
      start: Unix timestamp in seconds of the span start.
      end: Unix timestamp in seconds of the span end, after ``start``.
      now: Unix timestamp in seconds used for staleness.

    Returns:
      float | None: Energy in kWh, or None when the forecast is stale or does not cover the whole span.
    """
    covered_end = self._start + self._step * len(self._kw)
    if not self.is_current(now) or end <= start or start < self._start or end > covered_end:
      return None
    total = 0.0
    for index, power in enumerate(self._kw):
      slot_start = self._start + index * self._step
      overlap = min(end, slot_start + self._step) - max(start, slot_start)
      if overlap > 0:
        total += power * overlap / 3600
    return total

  def slots(self, first: int, end: int) -> dict[str, Any]:
    """Return the forecast slots that start in ``[first, end)``.

    Args:
      first: Unix timestamp in seconds of the span start.
      end: Unix timestamp in seconds of the span end.

    Returns:
      dict[str, Any]: ``start`` (the first slot returned, ``first`` when there is none), ``step`` and ``kw`` (rounded power per slot).
    """
    indexes = [index for index in range(len(self._kw)) if first <= self._start + index * self._step < end]
    start = self._start + indexes[0] * self._step if indexes else first
    return {"start": start, "step": self._step, "kw": [round(self._kw[index], 3) for index in indexes]}

  def as_dict(self) -> dict[str, Any]:
    """Return the extent of the forecast as plain data, for the result log.

    Returns:
      dict[str, Any]: ``start``, ``step``, ``slots`` (the number of slots) and ``received`` (Unix seconds).
    """
    return {"start": self._start, "step": self._step, "slots": len(self._kw), "received": self._received}
