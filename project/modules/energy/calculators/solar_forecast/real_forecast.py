"""Real forecast: cloud-based PV production forecast.

Public API:

  - ``SolarForecast``: turns a cloud forecast into PV power:

    - ``from_topology(topology, latitude, longitude, zone, max_age=6 * 3600)``: create the forecast from the ``solar`` devices of an energy topology
    - ``update(payload, received)``: replace the forecast; an invalid payload leaves the current forecast untouched
    - ``is_current(now)``: whether a forecast exists and is not stale
    - ``power_at(moment, now=None)``: the power in kW of the slot that holds a moment
    - ``energy(start, end, now)``: the energy in kWh between two moments; None unless the forecast covers the whole span

  Payload of ``SolarForecast.update``:

  - ``start``: Unix timestamp in seconds of the first slot.
  - ``step``: slot length in seconds, from 60 to 86400 (default 3600).
  - ``clouds``: mean cloud cover in percent (0 to 100) for each slot, at most ``self._MAX_SLOTS`` values.

Behavior:

  - The energy code does no weather I/O: a weather app delivers the clouds,
    normally through a named event.
  - Each slot gets ``clear_sky * SolarArray.cloud_factor(cloud)``, evaluated in the middle of the slot.
    ``SolarArray.clear_sky`` (see ``array_forecast.py``) supplies the cloud-free power at a moment.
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
from collections.abc import Mapping
from datetime import tzinfo
from typing import Any, ClassVar

from core.utils import is_number

# OWN MODULES
from .array_forecast import ClearSky, SolarArray


# =============================================================================
# SOLAR FORECAST CLASS
# =============================================================================
class SolarForecast:
  """Latest PV forecast as equal slots.

  Attributes:
    clear_sky: Callable returning cloud-free PV power in kW for a timestamp.
    max_age: Maximum forecast age in seconds.
    _start: Internal. Unix timestamp at the start of the forecast.
    _step: Internal. Forecast slot length in seconds.
    _kw: Internal. Forecast power in kW for each slot.
    _received: Internal. Unix timestamp when the forecast was received.
    _MAX_SLOTS: Maximum number of cloud slots accepted in one payload.
    _MIN_STEP: Minimum forecast slot length in seconds.
    _MAX_STEP: Maximum forecast slot length in seconds.
    _DEFAULT_STEP: Default forecast slot length in seconds.
    _PANEL_KEYS: Required settings carried by every solar topology device."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _MAX_SLOTS: ClassVar[int] = 400
  _MIN_STEP: ClassVar[int] = 60
  _MAX_STEP: ClassVar[int] = 86400
  _DEFAULT_STEP: ClassVar[int] = 3600
  _PANEL_KEYS: ClassVar[frozenset[str]] = frozenset(
    {
      "panel_tilt",
      "panel_azimuth",
      "panel_power",
      "panel_width",
      "panel_height",
      "panels_n",
      "panel_temp_coefficient",
      "panel_noct",
      "panel_temp_rated",
      "panel_roof_effect_coeff",
    }
  )

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, clear_sky: ClearSky, max_age: int = 6 * 3600) -> None:
    """Create an empty forecast.

    Args:
      clear_sky (ClearSky): Cloud-free PV power in kW at a Unix timestamp in seconds.
      max_age (int): Seconds after which the forecast is stale."""
    self.clear_sky = clear_sky
    self.max_age = max_age
    self._start = 0
    self._step = self._DEFAULT_STEP
    self._kw: list[float] = []
    self._received = 0

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def from_topology(cls, topology: Mapping[str, Any], latitude: float, longitude: float, zone: tzinfo, max_age: int = 6 * 3600) -> SolarForecast | None:
    """Create the forecast from the ``solar`` devices of an energy topology.

        Each solar device carries the complete ``self._PANEL_KEYS`` values in its ``settings``; there are no defaults. The cloud-free power of the devices
        on one inverter is summed and limited by that inverter ``power_out_max``.

    Args:
      topology (Mapping[str, Any]): Energy topology with ``solar`` and ``inverter`` devices.
      latitude (float): Latitude in degrees.
      longitude (float): Longitude in degrees.
      zone (tzinfo): Installation time zone.
      max_age (int): Seconds after which the forecast is stale.

    Returns:
      SolarForecast | None: The forecast, None when the topology has no solar devices.

    Raises:
      ValueError: A solar device lacks panel values, has unknown ones, or names an unknown inverter."""
    solar: Mapping[str, Mapping[str, Any]] = topology.get("solar") or {}
    if not solar:
      return None
    inverters: Mapping[str, Mapping[str, Any]] = topology.get("inverter") or {}
    limits: dict[str, float] = {}
    for name, device in solar.items():
      values = device.get("settings") or {}
      missing, unknown = cls._PANEL_KEYS - values.keys(), values.keys() - cls._PANEL_KEYS
      if missing or unknown:
        raise ValueError(f"solar {name!r}: missing {sorted(missing)}, unknown {sorted(unknown)}")
      inverter_id = device.get("inverter")
      inverter = inverters.get(inverter_id) if isinstance(inverter_id, str) else None
      if not isinstance(inverter_id, str) or inverter is None:
        raise ValueError(f"solar {name!r}: unknown inverter {inverter_id!r}")
      limits[inverter_id] = float(inverter["settings"]["power_out_max"])
    curves: dict[str, list[ClearSky]] = {}
    for device in solar.values():
      array = SolarArray(latitude, longitude, timezone=zone, obstructions=[], **device["settings"], inverter_power=limits[device["inverter"]])
      curves.setdefault(device["inverter"], []).append(array.clear_sky)

    def _clear_sky(moment: int) -> float:
      """Return the combined cloud-free power of all configured inverter groups.

      Args:
        moment: Unix timestamp in seconds for the requested moment.

      Returns:
        The combined cloud-free power in kW."""

      return sum(min(sum(curve(moment) for curve in group), limits[inverter_id]) for inverter_id, group in curves.items())

    return cls(_clear_sky, max_age)

  def update(self, payload: Mapping[str, Any], received: int) -> None:
    """Replace the forecast. An invalid payload leaves the current forecast untouched.

    Args:
      payload (Mapping[str, Any]): Clouds following the payload contract of this module.
      received (int): Unix timestamp in seconds of the moment the forecast arrived.

    Raises:
      ValueError: The payload breaks the contract; the message names the first problem."""
    start, step, clouds = payload.get("start"), payload.get("step", self._DEFAULT_STEP), payload.get("clouds")
    if not is_number(start, minimum=0):
      raise ValueError("solar forecast start must be a Unix timestamp in seconds")
    if not is_number(step, integer=True, minimum=self._MIN_STEP, maximum=self._MAX_STEP):
      raise ValueError(f"solar forecast step must be an integer from {self._MIN_STEP} to {self._MAX_STEP} seconds")
    if not isinstance(clouds, (list, tuple)) or not 0 < len(clouds) <= self._MAX_SLOTS:
      raise ValueError(f"solar forecast clouds must be a list of 1 to {self._MAX_SLOTS} values")
    if not all(is_number(value, minimum=0, maximum=100) for value in clouds):
      raise ValueError("solar forecast clouds must be percentages from 0 to 100")
    first = int(start)
    kw = [max(0.0, self.clear_sky(first + index * step + step // 2)) * SolarArray.cloud_factor(cloud) for index, cloud in enumerate(clouds)]
    if not all(math.isfinite(value) for value in kw):
      raise ValueError("solar forecast clear_sky gave a value that is not finite")
    self._start, self._step, self._kw, self._received = first, step, kw, received

  def is_current(self, now: int) -> bool:
    """Return True when a forecast exists and is not older than ``max_age``.

    Args:
      now: Current Unix timestamp in seconds."""
    return bool(self._kw) and now - self._received <= self.max_age

  def power_at(self, moment: int, now: int | None = None) -> float | None:
    """Return the forecast power in kW of the slot holding the moment, None when stale or outside the forecast.

    Args:
      moment (int): Unix timestamp in seconds.
      now (int | None): Unix timestamp in seconds used for staleness; defaults to ``moment``."""
    if not self.is_current(moment if now is None else now):
      return None
    index = (moment - self._start) // self._step
    return self._kw[index] if 0 <= index < len(self._kw) else None

  def energy(self, start: int, end: int, now: int) -> float | None:
    """Return the forecast energy in kWh between two moments, None when stale or when the forecast does not cover the whole span.

    Args:
      start (int): Unix timestamp in seconds of the span start.
      end (int): Unix timestamp in seconds of the span end, after ``start``.
      now (int): Unix timestamp in seconds used for staleness."""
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
