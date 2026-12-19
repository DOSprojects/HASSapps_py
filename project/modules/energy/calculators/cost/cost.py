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
from typing import Any

# OWN MODULES
from modules.persist import Persist

from ...rule import Rule
from .ledger import CostLedger

# =============================================================================
# GLOBALS
# =============================================================================
NUMBERS = {"save_every": 300, "max_gap": 300}


# =============================================================================
# COST CALCULATOR CLASS
# =============================================================================
class Cost(Rule):
  """Count the grid cost and the savings."""

  OPTIONS = frozenset({"grid", "home", "file", *NUMBERS})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the ledger and restore it from its file.

    Raises:
      ValueError: An input or an option is invalid."""
    super().__init__(*args, **kwargs)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.spec.input) != 2:
      problems.append(f"{where}.input: needs two inputs, the measurements and the tariff")
    self.grid, self.home = str(self.options.get("grid", "grid")), str(self.options.get("home", "total"))
    for key, device in (("grid", self.grid), ("home", self.home)):
      if device not in self.model.devices:
        problems.append(f"{where}.options.{key}: {device} is not a device of the topology")
    self.numbers: dict[str, float] = {}
    for key, default in NUMBERS.items():
      value = self.options.get(key, default)
      if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        problems.append(f"{where}.options.{key}: must be a number above 0")
        value = default
      self.numbers[key] = float(value)
    self.persist: Persist | None = None
    name = self.options.get("file", "")
    if not isinstance(name, str):
      problems.append(f"{where}.options.file: must be text")
    elif name:
      root = Path(self.ctx.store.project_root).resolve()
      path = (root / name).resolve()
      if path.is_relative_to(root):
        self.persist = Persist(path, logger=self.logger)
      else:
        problems.append(f"{where}.options.file: {name} escapes the project root")
    if problems:
      raise ValueError("; ".join(problems))
    self.solar = [device for device, info in self.model.devices.items() if info["kind"] == "solar"]
    self.ledger = CostLedger(int(self.numbers["max_gap"]))
    self.saved = 0.0
    if self.persist is not None and not self.ledger.load_state(self.persist.load(None), self.ctx.store.local_time.now()):
      self.logger.info("%s starts empty; no valid stored totals", self.name)

  async def on_tick(self, data: dict[str, Any]) -> None:
    """Count one reading and store the totals."""
    measured, tariff = (self.read(name) for name in self.spec.input)
    if measured is None or tariff is None:
      return
    at = int(data["at"])
    values = measured["values"]
    grid = values.get(self.grid, {})
    pv = sum(max(0.0, values[device]["power_out"]) for device in self.solar if "power_out" in values.get(device, {}))
    self.ledger.add(
      self.ctx.store.local_time.tstamp_to_dt(at), grid.get("power_in"), grid.get("power_out"), values.get(self.home, {}).get("power_in"), pv, tariff["import_price"], tariff["export_price"]
    )
    if self.persist is not None and at - self.saved >= self.numbers["save_every"]:
      self.saved = at
      await asyncio.to_thread(self.persist.save, self.ledger.to_state())
    self.put({"day": self.ledger.day.to_state(), "month": self.ledger.month.to_state()})
