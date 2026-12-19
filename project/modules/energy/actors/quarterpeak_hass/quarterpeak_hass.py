"""Actor ``quarterpeak_hass``: publish the quarter-hour peaks as Home Assistant sensors.

It has one or more inputs, arbitrators that pass on the ``quarterpeak_predict`` results. It only reports; it does not command a device. For each device
it writes the output entities named in the calculator options: the running energy (with the 30 second history in ``idx``, ``ac`` and ``ap``),
the prediction and the previous prediction (attributes ``l`` and ``a``), and the mean power when that entity is set. Use ``n_ticks`` to
limit the number of writes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any

from ...rule import Rule


class QuarterpeakHass(Rule):
  """Write the quarter peak sensors."""

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule.

    Raises:
      ValueError: The rule has no input."""
    super().__init__(*args, **kwargs)
    if not self.spec.input:
      raise ValueError(f"actors.{self.name}.input: needs at least one input, an arbitrator")

  async def on_tick(self, data: dict[str, Any]) -> None:
    """Write every sensor, then raise the first write error so the failure is logged and counted."""
    peaks = {device: entry for value in self.read_inputs() for device, entry in value["peaks"].items()}
    writes: list[Awaitable[Any]] = []
    for entry in peaks.values():
      result = entry["result"]
      history = {"idx": result.idx, "ac": [round(item, 2) for item in result.history_mean], "ap": [round(item, 2) for item in result.history_pred]}
      writes.append(self.hass.set_state(entry["run"], round(result.energy_run, 2), attributes=history))
      writes.append(self.hass.set_state(entry["predict"], round(result.predict, 2), attributes={"l": round(result.predict_lin, 2), "a": round(result.predict_alt, 2)}))
      writes.append(self.hass.set_state(entry["predict_prev"], round(result.prev_predict, 2), attributes={"l": round(result.prev_lin, 2), "a": round(result.prev_alt, 2)}))
      if "power_mean" in entry:
        writes.append(self.hass.set_state(entry["power_mean"], round(result.power_mean, 2)))
    outcomes = await asyncio.gather(*writes, return_exceptions=True)
    for outcome in outcomes:
      if isinstance(outcome, BaseException):
        raise outcome
