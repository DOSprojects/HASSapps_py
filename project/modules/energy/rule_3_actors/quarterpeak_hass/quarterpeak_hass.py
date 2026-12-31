"""Actor ``quarterpeak_hass``: publish the quarter-hour peaks as Home Assistant sensors.

Reports the quarter peaks. It does not command a device.

Public API:

  - ``QuarterpeakHass``: the ``Rule`` that writes, for each device:

    - the running energy, with the 30 second slots in the attributes ``idx``, ``current`` and ``predict``;
    - the prediction and the previous prediction, with the attributes ``l`` and ``a``;
    - the mean power, when that entity is set.

Settings:

  - None. The entities are the output entities named in the settings of the ``quarterpeak_predict`` calculator.
  - ``n_ticks``: use it to limit the number of writes.

Behavior:

  - The input is one or more ``quarterpeak_predict`` calculators, for example one per device.
    Their devices are merged; if two inputs hold the same device, the later input wins.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from typing import Any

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
class QuarterpeakHass(Rule):
  """Write the quarter peak sensors."""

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
      ValueError: The rule has no input.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    if not self.config.input:
      raise ValueError(f"actors.{self.name}.input: needs at least one input, a quarter peak calculator")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _run(self, state: PipelineState) -> None:
    """Write every sensor, then raise the first write error so the failure is logged and counted.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: No peak has a current result.
      BaseException: A sensor write fails.
    """
    peaks = {device: entry for value in self._read_all_inputs() for device, entry in value["peaks"].items()}
    sets: list[tuple[str, float, dict[str, Any] | None]] = []
    for entry in peaks.values():
      result = entry["result"]
      history = {"idx": result.idx, "current": [round(item, 2) for item in result.slot_current], "predict": [round(item, 2) for item in result.slot_predict]}
      sets.append((entry["run"], round(result.energy_run, 2), history))
      sets.append((entry["predict"], round(result.predict, 2), {"l": round(result.predict_lin, 2), "a": round(result.predict_alt, 2)}))
      sets.append((entry["predict_prev"], round(result.prev_predict, 2), {"l": round(result.prev_lin, 2), "a": round(result.prev_alt, 2)}))
      if "power_mean" in entry:
        sets.append((entry["power_mean"], round(result.power_mean, 2), None))
    if self.config.observe:
      for entity, value, attributes in sets:
        self._logger.info("%s: observe: set_state %s %s %s", self.name, entity, value, attributes)
      return
    outcomes = await asyncio.gather(
      *(Entities(self.ctx.state).set_state(entity, value, attributes=attributes) for entity, value, attributes in sets),
      return_exceptions=True,
    )
    for outcome in outcomes:
      if isinstance(outcome, BaseException):
        raise outcome
