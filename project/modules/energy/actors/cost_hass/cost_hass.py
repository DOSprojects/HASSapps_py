"""Actor ``cost_hass``: publish the cost totals as Home Assistant sensors.

Its one input is the ``cost`` calculator. Options: ``day`` (default ``sensor.ems_cost_day``) and ``month`` (default ``sensor.ems_cost_month``). The
state is the cost of the period in rounded currency units, the attributes are the other totals."""

from __future__ import annotations

import asyncio
from typing import ClassVar

# OWN MODULES
from core import AppContext

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore


class CostHass(Rule):
  """Write the day and month cost sensors.

  Attributes:
    _OPTIONS: Option keys the rule accepts.
    _entities: Output Home Assistant entities by period.

  """

  _OPTIONS: ClassVar[frozenset[str]] = frozenset({"day", "month"})

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: The input is not one quantity."""
    super().__init__(config, tick_seconds, model, ctx, store)
    if len(self.config.input) != 1:
      raise ValueError(f"actors.{self.name}.input: needs exactly one input, the cost")
    self._entities = {key: str(self._options.get(key, f"sensor.ems_cost_{key}")) for key in ("day", "month")}

  async def _run(self, state: PipelineState) -> None:
    """Write both sensors, then raise the first write error so the failure is logged and counted.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: The cost has no current result.
      BaseException: A sensor write fails."""
    (cost,) = self._read_inputs_or_stop(self.config.input[0])
    ts = int(self._at)
    writes = []
    for key, entity in self._entities.items():
      totals = cost[key]
      attributes = {"icon": "mdi:cash", "ts": ts, **{name: round(value, 3) for name, value in totals.items() if name != "cost"}}
      if self.config.observe:
        self._logger.info("%s: observe: set_state %s %s %s", self.name, entity, round(totals["cost"], 3), attributes)
      else:
        writes.append(self.ctx.state["hass"].set_state(entity, round(totals["cost"], 3), attributes=attributes))
    for outcome in await asyncio.gather(*writes, return_exceptions=True):
      if isinstance(outcome, BaseException):
        raise outcome
