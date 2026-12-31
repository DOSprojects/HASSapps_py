"""Actor ``cost_hass``: publish the cost totals as Home Assistant sensors.

Writes the totals of the ``cost`` calculator to two sensors, one for the day and one for the month. It only reports.

Public API:

  - ``CostHass``: the ``Rule`` that writes the sensors:

    - State: the ``cost`` of the period (import cost minus export income), rounded to 3 decimals, in the currency of the prices.
    - Attributes:

      - ``icon``: ``mdi:cash``
      - ``ts``: the time of the write (Unix seconds)
      - ``import_kwh``, ``export_kwh``, ``home_kwh``, ``pv_kwh``, ``unpriced_kwh``,
        ``savings_pv``, ``savings_battery``: the other totals of the ``cost`` calculator,
        rounded to 3 decimals.

Settings:

  - ``day_entity``: entity of the day total (required).
  - ``month_entity``: entity of the month total (required).

Behavior:

  - Reads the ``cost`` calculator (one input).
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
# CLASSES
# =============================================================================
class CostHass(Rule):
  """Write the day and month cost sensors.

  Attributes:
    _SETTINGS: Setting keys the rule accepts.
    _entities: Output Home Assistant entities by period.

  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"day_entity", "month_entity"})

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
      raise ValueError(f"actors.{self.name}.input: needs exactly one input, the cost")
    self._entities = {part: self._required_name(f"{part}_entity") for part in ("day", "month")}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _run(self, state: PipelineState) -> None:
    """Write both sensors, then raise the first write error so the failure is logged and counted.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: The cost has no current result.
      BaseException: A sensor write fails.
    """
    (cost,) = self._read_inputs_or_stop(self.config.input[0])
    ts = int(self._at)
    writes = []
    for key, entity in self._entities.items():
      totals = cost[key]
      attributes = {"icon": "mdi:cash", "ts": ts, **{name: round(value, 3) for name, value in totals.items() if name != "cost"}}
      if self.config.observe:
        self._logger.info("%s: observe: set_state %s %s %s", self.name, entity, round(totals["cost"], 3), attributes)
      else:
        writes.append(Entities(self.ctx.state).set_state(entity, round(totals["cost"], 3), attributes=attributes))
    for outcome in await asyncio.gather(*writes, return_exceptions=True):
      if isinstance(outcome, BaseException):
        raise outcome
