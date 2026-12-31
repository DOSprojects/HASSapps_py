"""Calculator ``cost``: count the grid cost and the savings per day and month.

Public API:

  - ``Cost``: the ``Rule`` that counts. Its result is:

    ::

      {
        "day": {...},
        "month": {...},
      }

    ``day`` counts from midnight and ``month`` from the first of the month, in local time.
    Both start again at zero when the period changes and hold these sums:

    - ``import_kwh``: energy taken from the grid
    - ``export_kwh``: energy fed into the grid
    - ``home_kwh``: energy used by the home
    - ``pv_kwh``: energy produced by the PV
    - ``unpriced_kwh``: grid energy for which no price was known,
      so it is missing from ``cost``
    - ``cost``: import cost minus export income, in the currency of the prices
    - ``savings_pv``: what the PV saved compared with having none
    - ``savings_battery``: what the battery saved compared with having none

Settings:

  - The devices whose ``power_in`` (and for the grid ``power_out``) are counted:

    - ``grid_device`` (required)
    - ``home_device`` (required)

    The PV power is the ``power_out`` of all devices of kind ``solar``.
  - ``file``: a JSON file inside the project root that restores the totals at start
    (required; an empty text keeps nothing).
  - ``save_every``: the shortest time between two saves, made in a worker thread
    (default 300 seconds).
  - ``max_gap``: the longest span that one reading stands for (default 300 seconds);
    see ``ledger.py``.

Behavior:

  - The inputs are ``measurements`` and ``current_tariff``.
  - A reading counts for the time since the previous one,
    at most ``max_gap`` seconds, so a pause does not add energy.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import ClassVar

from core import AppContext
from core.utils import is_number

# OWN MODULES
from modules.persist import Persist

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule
from .ledger import CostLedger


# =============================================================================
# COST CALCULATOR CLASS
# =============================================================================
class Cost(Rule):
  """Count grid energy costs and savings for the configured devices.

  Attributes:
    _NUMBERS: ClassVar. Default positive intervals in seconds for persistence and ledger integration.
    _SETTINGS: ClassVar. Supported setting names.
    _grid: Internal. Device whose import and export powers represent grid exchange.
    _home: Internal. Device whose import power represents household consumption.
    _numbers: Internal. Validated numeric timing settings, in seconds.
    _persist: Internal. Optional project-relative persistence backend.
    _solar: Internal. Solar device identifiers whose exported power contributes to PV production.
    _ledger: Internal. Running daily and monthly cost totals.
    _saved: Internal. Unix timestamp of the last persisted ledger snapshot.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _NUMBERS: ClassVar[dict[str, int]] = {"save_every": 300, "max_gap": 300}
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"grid_device", "home_device", "file", *_NUMBERS})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the cost ledger, validate device and timing settings, and restore persisted totals when configured.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An input, setting, device, or persistence path is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 2:
      problems.append(f"{where}.input: needs two inputs, the measurements and the tariff")
    self._grid, self._home = self._required_name("grid_device"), self._required_name("home_device")
    for key, device in (("grid_device", self._grid), ("home_device", self._home)):
      if device not in self._model.devices:
        problems.append(f"{where}.settings.{key}: {device} is not a device of the topology")
    self._numbers: dict[str, float] = {}
    for key, default in self._NUMBERS.items():
      value = self._settings.get(key, default)
      if not is_number(value, above=0):
        problems.append(f"{where}.settings.{key}: must be a number above 0")
        value = default
      self._numbers[key] = float(value)
    self._persist: Persist | None = None
    name = self._required_name("file", allow_empty=True)
    if name:
      root = Path(self.ctx.store.project_root).resolve()
      path = (root / name).resolve()
      if path.is_relative_to(root):
        self._persist = Persist(path, logger=self._logger)
      else:
        problems.append(f"{where}.settings.file: {name} escapes the project root")
    if problems:
      raise ValueError("; ".join(problems))
    self._solar = [device for device, info in self._model.devices.items() if info["kind"] == "solar"]
    self._ledger = CostLedger(int(self._numbers["max_gap"]))
    self._saved = 0.0
    if self._persist is not None and not self._ledger.load_state(self._persist.load(None), self.ctx.store.local_time.now()):
      self._logger.info("%s starts empty; no valid stored totals", self.name)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _run(self, state: PipelineState) -> None:
    """Integrate one measurement with the ledger, persist it when due, and publish daily and monthly totals.

    Args:
      state: Run state of the current pipeline tick.
    """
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
