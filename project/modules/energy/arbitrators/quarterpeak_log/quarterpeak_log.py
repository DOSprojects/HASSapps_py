"""Arbitrator ``quarterpeak_log``: log the quarter-hour peaks and pass them on unchanged.

Its inputs are one or more ``quarterpeak_predict`` quantities, for example one per device. It merges their ``peaks`` into one result and stores
that as its own decision, so an actor can read it as the last arbitrator. Inputs that are missing are left out; with none, nothing is stored."""

from __future__ import annotations

from typing import ClassVar

# OWN MODULES
from core import AppContext

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore


class QuarterpeakLog(Rule):
  """Log the running and predicted peak of every device.

  Attributes:
    _OPTIONS: Option keys the rule accepts.
    _log_every: Number of ticks between log lines.

  """

  _OPTIONS: ClassVar[frozenset[str]] = frozenset({"log_every_ticks"})

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: The rule has no input, or ``log_every_ticks`` is not a whole number of at least 1."""
    super().__init__(config, tick_seconds, model, ctx, store)
    if not self.config.input:
      raise ValueError(f"arbitrators.{self.name}.input: needs at least one input, a quarter peak calculator")
    every = self._options.get("log_every_ticks", 12)
    if isinstance(every, bool) or not isinstance(every, int) or every < 1:
      raise ValueError(f"arbitrators.{self.name}.options.log_every_ticks: must be a whole number of at least 1")
    self._log_every = every

  def _run(self, state: PipelineState) -> None:
    """Log one line per device when it is time, and store the merged input results.

    Args:
      state: Run state of the tick, shared with the other rules."""
    peaks = {device: entry for value in self._read_all_inputs() for device, entry in value["peaks"].items()}
    if not peaks:
      return
    for device, entry in peaks.items() if self._tick % self._log_every == 0 else ():
      result = entry["result"]
      self._logger.info(
        "%s: quarter peak %.3f kWh used, predicted %.3f kW, %d s left%s",
        device, result.energy_run, result.predict, entry["duration_left"], "" if entry["updated"] else " (old reading)",
      )
    self._store_result({"peaks": peaks})
