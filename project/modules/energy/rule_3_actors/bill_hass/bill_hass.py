"""Actor ``bill_hass``: publish the day cost of electricity and gas as Home Assistant sensors.

Writes the totals of the ``bill`` calculator to four sensors: for electricity and for gas, the variable cost and the all-in cost of today. It only reports.

Public API:

  - ``BillHass``: the ``Rule`` that writes the sensors:

    - State: the cost in EUR, rounded to 3 decimals.
    - Attributes: ``icon`` (``mdi:cash``), ``ts`` (the time of the write, Unix seconds), ``day`` (the local date counted) and the energy sums
      (``import_kwh``, ``export_kwh`` and ``unpriced_kwh`` for electricity; ``m3``, ``kwh`` and ``unpriced_kwh`` for gas), rounded to 3 decimals.

Settings:

  - ``electricity_variable_entity``: entity (required).
  - ``electricity_all_in_entity``: entity (required).
  - ``gas_variable_entity``: entity (required).
  - ``gas_all_in_entity``: entity (required).

Behavior:

  - Reads the ``bill`` calculator (one input).
  - In observe mode it logs the write and does not send it.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from typing import ClassVar

# OWN MODULES
from core import AppContext
from core.entities import Entities

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule

# =============================================================================
# GLOBALS
# =============================================================================
SENSORS = {
  "electricity_variable_entity": ("electricity", "variable"),
  "electricity_all_in_entity": ("electricity", "all_in"),
  "gas_variable_entity": ("gas", "variable"),
  "gas_all_in_entity": ("gas", "all_in"),
}
COSTS = frozenset({"variable", "all_in"})


# =============================================================================
# CLASSES
# =============================================================================
class BillHass(Rule):
  """Write the four day cost sensors.

  Attributes:
    _SETTINGS: ClassVar. Setting keys the rule accepts.
    _entities: Internal. Output entity per setting key.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset(SENSORS)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: The input is not one quantity.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    if len(self.config.input) != 1:
      raise ValueError(f"actors.{self.name}.input: needs exactly one input, the bill")
    self._entities = {key: self._required_name(key) for key in SENSORS}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _run(self, state: PipelineState) -> None:
    """Write the sensors, then raise the first write error so the failure is logged and counted.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: The bill has no current result.
      BaseException: A sensor write fails.
    """
    (bill,) = self._read_inputs_or_stop(self.config.input[0])
    ts = int(self._at)
    writes = []
    for key, (part, cost) in SENSORS.items():
      totals = bill[part]
      entity = self._entities[key]
      attributes = {"icon": "mdi:cash", "ts": ts, "day": bill["day"], **{name: round(value, 3) for name, value in totals.items() if name not in COSTS}}
      if self.config.observe:
        self._logger.info("%s: observe: set_state %s %s %s", self.name, entity, round(totals[cost], 3), attributes)
      else:
        writes.append(Entities(self.ctx.state).set_state(entity, round(totals[cost], 3), attributes=attributes))
    for outcome in await asyncio.gather(*writes, return_exceptions=True):
      if isinstance(outcome, BaseException):
        raise outcome
