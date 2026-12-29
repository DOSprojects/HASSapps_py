"""Calculator ``solar_surplus``: the PV production above the home consumption.

Public API:

  - ``SolarSurplus``: the ``Rule`` that computes the surplus. Its result is:

    ::

      {
        "surplus": kW,
      }

    - ``surplus``: ``production - home consumption`` in kW.
      Never below zero: a home that uses more than the PV makes gives 0, not a negative number.
    - ``surplus_loads`` switches loads on while it is positive.

Settings:

  - ``home``: the device whose ``power_in`` is the home consumption (default ``total``).

Behavior:

  - The input is the ``measurements`` calculator (one input).
  - The production is the sum of the ``power_out`` of all devices of kind ``solar``,
    each at least zero.
    A missing reading counts as zero.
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
    _solar: Internal. Solar device identifiers contributing non-negative ``power_out``."""

  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"home"})

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and validate its measurements input and household device.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: The input or household device setting is invalid."""
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self._home = str(self._settings.get("home", "total"))
    if self._home not in self._model.devices:
      problems.append(f"{where}.settings.home: {self._home} is not a device of the topology")
    if problems:
      raise ValueError("; ".join(problems))
    self._solar = [device for device, info in self._model.devices.items() if info["kind"] == "solar"]

  def _run(self, state: PipelineState) -> None:
    """Store PV production minus household consumption, clamped to zero.

    Args:
      state: Run state of the current pipeline tick."""
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    values = measured["values"]
    production = sum(max(0.0, values.get(device, {}).get("power_out", 0.0)) for device in self._solar)
    self._store_result({"surplus": max(0.0, production - values.get(self._home, {}).get("power_in", 0.0))})
