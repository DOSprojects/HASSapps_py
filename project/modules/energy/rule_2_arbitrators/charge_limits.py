"""Charge limits: battery charging limits of the inverters, shared by the arbitrators that charge: ``surplus_loads``, ``grid_charge`` and ``plan_charge``.

Public API:

  - ``ChargeLimits``: the charging limits:

    - ``limit(where, info, key, problems)``: a numeric limit of the device ``settings``, 0 and a problem when it is missing
    - ``charging(values, inverter)``: the total charge of the batteries of one inverter in kW
    - ``charge_cap(values, inverter, requested)``: a requested total charge of one inverter, limited by its batteries and its input headroom

Behavior:

  - A battery without a level (``cap_pct``) is left out of the available charge and logged once as a warning while the reading is missing.
  - A battery and a solar device belong to the inverter named in their ``inverter`` key.
    The inverter needs ``power_in_max``, the battery ``power_in_max`` and ``cap_pct_max``.
  - Readings are the ``values`` of the ``measurements`` result.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import logging
from typing import Any

# OWN MODULES
from core.utils import is_number

from ..model.model import EnergyModel


# =============================================================================
# CLASSES
# =============================================================================
class ChargeLimits:
  """The charging limits of the inverters and their batteries, with what they can charge now.

  Attributes:
    in_max: Per inverter: the maximum input power in kW.
    batteries: Per battery: its inverter, its maximum charge power in kW and its maximum level in percent.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, model: EnergyModel, where: str, problems: list[str], logger: logging.Logger) -> None:
    """Read the limits of the topology; a missing or invalid limit is recorded in ``problems``.

    Args:
      model: The topology model.
      where: Path of the value used in problem messages.
      problems: The problems to keep.
      logger: Log of the rule, used to warn about a battery without a level.
    """
    self._where = where
    self._logger = logger
    self._unknown: set[str] = set()
    self.in_max: dict[str, float] = {}
    self.batteries: dict[str, tuple[str, float, float]] = {}
    for device, info in model.devices.items():
      if info["kind"] == "inverter":
        self.in_max[device] = self.limit(f"{where}: inverter {device}", info, "power_in_max", problems)
    for device, info in model.devices.items():
      if info["kind"] != "battery":
        continue
      owner = info["config"].get("inverter")
      if owner not in self.in_max:
        problems.append(f"{where}: battery {device}: inverter {owner!r} is not an inverter of the topology")
        continue
      power_max = self.limit(f"{where}: battery {device}", info, "power_in_max", problems)
      cap_max = self.limit(f"{where}: battery {device}", info, "cap_pct_max", problems)
      self.batteries[device] = (owner, power_max, cap_max)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
  def limit(where: str, info: dict[str, Any], key: str, problems: list[str]) -> float:
    """Return a numeric limit of the device ``settings``, 0 and a problem when it is missing.

    Args:
      where: Path of the value used in problem messages.
      info: Device information of the topology model.
      key: Setting name.
      problems: List to which problems are appended.

    Returns:
      float: The limit, or 0 when it is missing.
    """
    value = (info["config"].get("settings") or {}).get(key)
    if not is_number(value):
      problems.append(f"{where}.settings.{key}: must be a number")
      return 0.0
    return float(value)

  def charging(self, values: dict[str, dict[str, float]], inverter: str) -> float:
    """Return the total charge of the batteries of one inverter in kW.

    Args:
      values: Readings per device name.
      inverter: Inverter name.

    Returns:
      float: Total charge in kW.
    """
    return sum(self._battery_in(values, battery) for battery, (owner, _, _) in self.batteries.items() if owner == inverter)

  def charge_cap(self, values: dict[str, dict[str, float]], inverter: str, requested: float) -> float:
    """Limit a requested total charge of one inverter by its batteries and its input headroom.

    Args:
      values: Readings per device name.
      inverter: Inverter name.
      requested: Requested charge in kW.

    Returns:
      float: The charge limited by the batteries and the input headroom, in kW.
    """
    charging = self.charging(values, inverter)
    available = 0.0
    for battery, (owner, power_max, soc_max) in self.batteries.items():
      soc = self._level(values, battery)
      if owner == inverter and soc is not None and soc < soc_max:
        available += power_max
    reading = values.get(inverter, {})
    power_in = max(0.0, reading["power_in"]) if "power_in" in reading else charging
    return min(max(0.0, requested), available, max(0.0, self.in_max[inverter] - power_in) + charging)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _level(self, values: dict[str, dict[str, float]], battery: str) -> float | None:
    """Return the level of a battery in percent, and warn once while the reading is missing.

    Args:
      values: Readings per device name.
      battery: Battery name.

    Returns:
      float | None: The level, or None when there is no reading.
    """
    soc = values.get(battery, {}).get("cap_pct")
    if soc is not None:
      self._unknown.discard(battery)
    elif battery not in self._unknown:
      self._unknown.add(battery)
      self._logger.warning("%s: battery %s has no level (cap_pct), it is left out of the charge", self._where, battery)
    return soc
  @staticmethod
  def _battery_in(values: dict[str, dict[str, float]], battery: str) -> float:
    """Return the charge of a battery in kW.

    Args:
      values: Readings per device name.
      battery: Battery name.

    Returns:
      float: Charge in kW.
    """
    reading = values.get(battery, {})
    return max(0.0, -reading["power_in_out"]) if "power_in_out" in reading else reading.get("power_in", 0.0)
