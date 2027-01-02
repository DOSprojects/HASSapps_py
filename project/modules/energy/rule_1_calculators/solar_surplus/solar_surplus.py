"""Calculator ``solar_surplus``: the PV production above the home consumption, and the power that goes to the grid.

Public API:

  - ``SolarSurplus``: the ``Rule`` that computes the surplus. Its result is:

    ::

      {
        "surplus": kW,
        "export": kW,
      }

    - ``surplus``: ``production - home consumption`` in kW, the power the batteries and the loads can share.
      Never below zero: a home that uses more than the PV makes gives 0, not a negative number.
      The charge arbitrators use it.
    - ``export``: the ``power_out`` of the grid device in kW: what the batteries and the loads leave over.
      Never below zero. ``surplus_loads`` switches loads on while it is positive.

Settings:

  - ``home_device``: the device whose ``power_in`` is the home consumption (required).
  - ``grid_device``: the device whose ``power_out`` is the power to the grid (required).

Behavior:

  - The input is the ``measurements`` calculator (one input).
  - The production is the sum of the ``power_out`` of all devices of kind ``solar``,
    each at least zero.
    A missing reading counts as zero.
  - The export is the grid ``power_out``; a missing reading counts as zero.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import ClassVar

# OWN MODULES
from core import AppContext

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule


# =============================================================================
# SOLAR SURPLUS CALCULATOR CLASS
# =============================================================================
class SolarSurplus(Rule):
  """Calculate PV production that exceeds household consumption.

  Attributes:
    _SETTINGS: ClassVar. Supported setting names.
    _home: Internal. Device whose ``power_in`` field is household consumption.
    _grid: Internal. Device whose ``power_out`` field is the power to the grid.
    _solar: Internal. Solar device identifiers contributing non-negative ``power_out``.
    _missing: Internal. Readings that were missing on the last tick, so the warning is logged once per change.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"home_device", "grid_device"})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and validate its measurements input and household device.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: The input or household device setting is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self._home = self._required_name("home_device")
    self._grid = self._required_name("grid_device")
    for key, device in (("home_device", self._home), ("grid_device", self._grid)):
      if device not in self._model.devices:
        problems.append(f"{where}.settings.{key}: {device} is not a device of the topology")
    if problems:
      raise ValueError("; ".join(problems))
    self._solar = [device for device, info in self._model.devices.items() if info["kind"] == "solar"]
    self._missing: list[str] = []

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Store PV production minus household consumption, clamped to zero.

    Args:
      state: Run state of the current pipeline tick.
    """
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    values = measured["values"]
    missing = sorted(
      [f"{device} power_out" for device in self._solar if "power_out" not in values.get(device, {})]
      + ([f"{self._home} power_in"] if "power_in" not in values.get(self._home, {}) else [])
      + ([f"{self._grid} power_out"] if "power_out" not in values.get(self._grid, {}) else [])
    )
    if missing != self._missing:
      if missing:
        self._logger.warning("%s: no reading of %s; counted as 0 kW", self.name, missing)
      self._missing = missing
    production = sum(max(0.0, values.get(device, {}).get("power_out", 0.0)) for device in self._solar)
    self._store_result({
      "surplus": max(0.0, production - values.get(self._home, {}).get("power_in", 0.0)),
      "export": max(0.0, values.get(self._grid, {}).get("power_out", 0.0)),
    })
