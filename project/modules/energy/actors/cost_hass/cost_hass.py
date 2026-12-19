"""Actor ``cost_hass``: publish the cost totals as Home Assistant sensors.

Its one input is the ``cost`` calculator. Options: ``day`` (default ``sensor.ems_cost_day``) and ``month`` (default ``sensor.ems_cost_month``). The
state is the cost of the period in rounded currency units, the attributes are the other totals."""

from __future__ import annotations

import asyncio
from typing import Any

from ...rule import Rule


class CostHass(Rule):
  """Write the day and month cost sensors."""

  OPTIONS = frozenset({"day", "month"})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule.

    Raises:
      ValueError: The input is not one quantity."""
    super().__init__(*args, **kwargs)
    if len(self.spec.input) != 1:
      raise ValueError(f"actors.{self.name}.input: needs exactly one input, the cost")
    self.entities = {key: str(self.options.get(key, f"sensor.ems_cost_{key}")) for key in ("day", "month")}

  async def on_tick(self, data: dict[str, Any]) -> None:
    """Write both sensors, then raise the first write error so the failure is logged and counted."""
    cost = self.read(self.spec.input[0])
    if cost is None:
      return
    ts = int(data["at"])
    writes = []
    for key, entity in self.entities.items():
      totals = cost[key]
      attributes = {name: round(value, 3) for name, value in totals.items() if name != "cost"}
      writes.append(self.hass.set_state(entity, round(totals["cost"], 3), attributes={"icon": "mdi:cash", "ts": ts, **attributes}))
    for outcome in await asyncio.gather(*writes, return_exceptions=True):
      if isinstance(outcome, BaseException):
        raise outcome
