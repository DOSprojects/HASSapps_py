"""Calculator ``cost``: count the grid cost and the savings per day and month.

Inputs: ``measurements`` and ``tariff``. Options: ``grid`` (default ``grid``) and ``home`` (default ``total``), the devices whose ``power_in`` (and for
the grid ``power_out``) are counted; the PV power is the ``power_out`` of all devices of kind ``solar``. ``file`` (default empty) is a JSON file
inside the project root that restores the totals at start; ``save_every`` (default 300 seconds) is the shortest time between two saves, made in a
worker thread. ``max_gap`` (default 300 seconds) is the longest span that one reading stands for; see ``ledger.py``.

The result is ``{"day": {...}, "month": {...}}`` with the totals of ``ledger.Totals.to_state``."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import math
from pathlib import Path
from typing import ClassVar

from core import AppContext

# OWN MODULES
from modules.persist import Persist

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore
from .ledger import CostLedger


# =============================================================================
# COST CALCULATOR CLASS
# =============================================================================
class Cost(Rule):
  """Count grid energy costs and savings for the configured devices.

  Attributes:
    _NUMBERS: ClassVar. Default positive intervals in seconds for persistence and ledger integration.
    _OPTIONS: ClassVar. Supported option names.
    _grid: Internal. Device whose import and export powers represent grid exchange.
    _home: Internal. Device whose import power represents household consumption.
    _numbers: Internal. Validated numeric timing options, in seconds.
    _persist: Internal. Optional project-relative persistence backend.
    _solar: Internal. Solar device identifiers whose exported power contributes to PV production.
    _ledger: Internal. Running daily and monthly cost totals.
    _saved: Internal. Unix timestamp of the last persisted ledger snapshot."""

  _NUMBERS: ClassVar[dict[str, int]] = {"save_every": 300, "max_gap": 300}
  _OPTIONS: ClassVar[frozenset[str]] = frozenset({"grid", "home", "file", *_NUMBERS})

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the cost ledger, validate device and timing options, and restore persisted totals when configured.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An input, option, device, or persistence path is invalid."""
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 2:
      problems.append(f"{where}.input: needs two inputs, the measurements and the tariff")
    self._grid, self._home = str(self._options.get("grid", "grid")), str(self._options.get("home", "total"))
    for key, device in (("grid", self._grid), ("home", self._home)):
      if device not in self._model.devices:
        problems.append(f"{where}.options.{key}: {device} is not a device of the topology")
    self._numbers: dict[str, float] = {}
    for key, default in self._NUMBERS.items():
      value = self._options.get(key, default)
      if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        problems.append(f"{where}.options.{key}: must be a number above 0")
        value = default
      self._numbers[key] = float(value)
    self._persist: Persist | None = None
    name = self._options.get("file", "")
    if not isinstance(name, str):
      problems.append(f"{where}.options.file: must be text")
    elif name:
      root = Path(self.ctx.store.project_root).resolve()
      path = (root / name).resolve()
      if path.is_relative_to(root):
        self._persist = Persist(path, logger=self._logger)
      else:
        problems.append(f"{where}.options.file: {name} escapes the project root")
    if problems:
      raise ValueError("; ".join(problems))
    self._solar = [device for device, info in self._model.devices.items() if info["kind"] == "solar"]
    self._ledger = CostLedger(int(self._numbers["max_gap"]))
    self._saved = 0.0
    if self._persist is not None and not self._ledger.load_state(self._persist.load(None), self.ctx.store.local_time.now()):
      self._logger.info("%s starts empty; no valid stored totals", self.name)

  async def _run(self, state: PipelineState) -> None:
    """Integrate one measurement with the ledger, persist it when due, and publish daily and monthly totals.

    Args:
      state: Run state of the current pipeline tick."""
    measured, tariff = self._read_inputs_or_stop(*self.config.input)
    at = int(self._at)
    values = measured["values"]
    grid = values.get(self._grid, {})
    pv = sum(max(0.0, values[device]["power_out"]) for device in self._solar if "power_out" in values.get(device, {}))
    self._ledger.add(
      self.ctx.store.local_time.tstamp_to_dt(at),
      grid.get("power_in"), grid.get("power_out"), values.get(self._home, {}).get("power_in"), pv,
      tariff["import_price"], tariff["export_price"],
    )
    if self._persist is not None and at - self._saved >= self._numbers["save_every"]:
      self._saved = at
      await asyncio.to_thread(self._persist.save, self._ledger.to_state())
    self._store_result({"day": self._ledger.day.to_state(), "month": self._ledger.month.to_state()})
