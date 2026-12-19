"""Arbitrator ``quarterpeak_log``: log the quarter-hour peaks and pass them on unchanged.

Its inputs are one or more ``quarterpeak_predict`` quantities, for example one per device. It merges their ``peaks`` into one result and stores
that as its own decision, so an actor can read it as the last arbitrator. Inputs that are missing are left out; with none, nothing is stored."""

from __future__ import annotations

from typing import Any

from ...rule import Rule


class QuarterpeakLog(Rule):
  """Log the running and predicted peak of every device.

  Options: ``log_every_ticks`` (default 12) is the number of ticks between two log lines; the result is passed on in every tick."""

  OPTIONS = frozenset({"log_every_ticks"})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule.

    Raises:
      ValueError: The rule has no input, or ``log_every_ticks`` is not a whole number of at least 1."""
    super().__init__(*args, **kwargs)
    if not self.spec.input:
      raise ValueError(f"arbitrators.{self.name}.input: needs at least one input, a quarter peak calculator")
    every = self.options.get("log_every_ticks", 12)
    if isinstance(every, bool) or not isinstance(every, int) or every < 1:
      raise ValueError(f"arbitrators.{self.name}.options.log_every_ticks: must be a whole number of at least 1")
    self.log_every = every

  def on_tick(self, data: dict[str, Any]) -> None:
    """Log one line per device when it is time, and store the merged input results."""
    peaks = {device: entry for value in self.read_inputs() for device, entry in value["peaks"].items()}
    if not peaks:
      return
    for device, entry in peaks.items() if self.tick % self.log_every == 0 else ():
      result = entry["result"]
      self.logger.info(
        "%s: quarter peak %.3f kWh used, predicted %.3f kW, %d s left%s",
        device, result.energy_run, result.predict, entry["duration_left"], "" if entry["fresh"] else " (old reading)",
      )
    self.put({"peaks": peaks})
