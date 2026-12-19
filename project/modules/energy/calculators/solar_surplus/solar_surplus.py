"""Calculator ``solar_surplus``: the PV production above the home consumption.

Option: ``home`` (default ``total``), the device whose ``power_in`` is the home consumption. Its one input is the ``measurements`` calculator. The
production is the sum of the ``power_out`` of all devices of kind ``solar``, each at least zero. A missing reading counts as zero.

The result is ``{"surplus": kW}``, never below zero."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any

# OWN MODULES
from ...rule import Rule


# =============================================================================
# SOLAR SURPLUS CALCULATOR CLASS
# =============================================================================
class SolarSurplus(Rule):
  """Give the PV production above the home consumption."""

  OPTIONS = frozenset({"home"})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule.

    Raises:
      ValueError: The input or an option is invalid."""
    super().__init__(*args, **kwargs)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.spec.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self.home = str(self.options.get("home", "total"))
    if self.home not in self.model.devices:
      problems.append(f"{where}.options.home: {self.home} is not a device of the topology")
    if problems:
      raise ValueError("; ".join(problems))
    self.solar = [device for device, info in self.model.devices.items() if info["kind"] == "solar"]

  def on_tick(self, data: dict[str, Any]) -> None:
    """Store the surplus of this tick."""
    measured = self.read(self.spec.input[0])
    if measured is None:
      return
    values = measured["values"]
    production = sum(max(0.0, values.get(device, {}).get("power_out", 0.0)) for device in self.solar)
    self.put({"surplus": max(0.0, production - values.get(self.home, {}).get("power_in", 0.0))})
