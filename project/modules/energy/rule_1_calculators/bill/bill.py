"""Calculator ``bill``: count the cost of today for electricity and gas, without and with the fixed costs.

Public API:

  - ``Bill``: the ``Rule`` that counts. Its result is:

    ::

      {
        "day": "2024-01-03",
        "electricity": {...},
        "gas": {...},
      }

    ``day`` is the local date being counted. Both parts start again at zero when it changes. They hold:

    - ``variable``: the energy cost in EUR. For electricity it is the import cost minus the export income.
    - ``all_in``: ``variable`` plus the fixed costs of the day so far, in EUR.
    - ``unpriced_kwh``: energy for which no price was known, so it is missing from the costs.
    - Electricity: ``import_kwh`` and ``export_kwh``. Gas: ``m3`` and ``kwh``.

Settings:

  - ``grid_device``: the topology device whose ``power_in`` and ``power_out`` are the grid exchange (required).
  - ``gas_entity``: the entity of the gas meter in m3, a total that only grows (required; an empty text counts no gas).
  - ``file``: a JSON file inside the project root that restores the totals at start (required; an empty text keeps nothing).
  - ``save_every``: the shortest time between two saves, made in a worker thread (default 300 seconds).
  - ``max_gap``: the longest span that one power reading stands for (default 300 seconds).

Behavior:

  - The first input is ``measurements``, the second is the ``prices`` of ``read_prices``.
  - The price version of the day and the low tariff calendar come from ``prices``; see ``prices/pricing.py`` for the prices.
  - The fixed costs of a year are spread evenly over 365 days and over the hours of the day, so ``all_in`` rises smoothly.
  - Gas is the growth of the meter since the previous reading times ``gas_kwh_per_m3`` of the prices.
    A meter that goes down is taken as a replaced meter and counts nothing.
  - Without ``prices`` the energy counts as unpriced.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from core.entities import Entities
from core.utils import is_number
from core.utils_time import trunc_to_day
from modules.persist import Persist

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...prices.pricing import electricity_export_price, electricity_fixed_year, electricity_import_price, gas_fixed_year, gas_price, is_low, version_at
from ...result_store import ResultStore
from ...rule import PipelineState, Rule

# =============================================================================
# GLOBALS
# =============================================================================
DAYS_PER_YEAR = 365
SECONDS_PER_DAY = 86400
ELECTRICITY_KEYS = ("import_kwh", "export_kwh", "unpriced_kwh", "variable")
GAS_KEYS = ("m3", "kwh", "unpriced_kwh", "variable")


# =============================================================================
# BILL CALCULATOR CLASS
# =============================================================================
class Bill(Rule):
  """Count the daily electricity and gas cost with and without the fixed costs.

  Attributes:
    _NUMBERS: ClassVar. Default positive intervals in seconds for saving and for one reading.
    _SETTINGS: ClassVar. Supported setting names.
    _device: Internal. Device whose powers are the grid exchange.
    _gas: Internal. Entity of the gas meter, empty for none.
    _numbers: Internal. Validated timing settings, in seconds.
    _persist: Internal. Optional project-relative persistence backend.
    _day: Internal. Local date being counted, empty before the first reading.
    _electricity: Internal. Running electricity sums of the day.
    _gas_totals: Internal. Running gas sums of the day.
    _last_gas: Internal. Previous gas meter reading, None before the first.
    _last_at: Internal. Timestamp of the previous power reading, None before the first.
    _saved: Internal. Unix timestamp of the last save.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _NUMBERS: ClassVar[dict[str, int]] = {"save_every": 300, "max_gap": 300}
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"grid_device", "gas_entity", "file", *_NUMBERS})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Validate the settings and restore saved totals when configured.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An input, setting, device or persistence path is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if not 1 <= len(self.config.input) <= 2:
      problems.append(f"{where}.input: needs the measurements and optionally the prices")
    self._device = self._required_name("grid_device")
    if self._device not in self._model.devices:
      problems.append(f"{where}.settings.grid_device: {self._device} is not a device of the topology")
    self._gas = self._required_name("gas_entity", allow_empty=True)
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
    self._day = ""
    self._electricity: dict[str, float] = dict.fromkeys(ELECTRICITY_KEYS, 0.0)
    self._gas_totals: dict[str, float] = dict.fromkeys(GAS_KEYS, 0.0)
    self._last_gas: float | None = None
    self._last_at: float | None = None
    self._saved = 0.0
    if self._persist is not None:
      self._restore(self._persist.load(None), self.ctx.store.local_time.now().strftime("%Y-%m-%d"))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _run(self, state: PipelineState) -> None:
    """Count one reading, save when due and publish the day totals.

    Args:
      state: Run state of the current pipeline tick.
    """
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    at = float(self._at)
    moment = self.ctx.store.local_time.timestamp_to_datetime(at)
    day = moment.strftime("%Y-%m-%d")
    if day != self._day:
      self._day = day
      self._electricity, self._gas_totals = dict.fromkeys(ELECTRICITY_KEYS, 0.0), dict.fromkeys(GAS_KEYS, 0.0)
      self._last_at = None
    client = Entities(self.ctx.state)
    prices = self._read_input(self.config.input[1]) if len(self.config.input) > 1 else None
    usage = prices["usage"] if prices else {}
    electricity = version_at(prices["electricity"], day) if prices else None
    gas = version_at(prices["gas"], day) if prices else None
    low = is_low(prices["calendar"], moment) if prices else False
    self._count_electricity(measured["values"].get(self._device, {}), at, electricity, low)
    self._count_gas(client, at, gas, float(usage.get("gas_kwh_per_m3", 0)))
    self._last_at = at
    fraction = (moment - trunc_to_day(moment)).total_seconds() / SECONDS_PER_DAY
    fixed_electricity = electricity_fixed_year(electricity, float(usage.get("capacity_kw", 0))) if electricity else 0.0
    fixed_gas = gas_fixed_year(gas) if gas else 0.0
    if self._persist is not None and at - self._saved >= self._numbers["save_every"]:
      self._saved = at
      await asyncio.to_thread(self._persist.save, self._to_state())
    self._store_result({
      "day": day,
      "electricity": {**self._electricity, "all_in": self._electricity["variable"] + fixed_electricity / DAYS_PER_YEAR * fraction},
      "gas": {**self._gas_totals, "all_in": self._gas_totals["variable"] + fixed_gas / DAYS_PER_YEAR * fraction},
    })

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _count_electricity(self, grid: dict[str, float], at: float, version: Any, low: bool) -> None:
    """Add the energy of the span since the previous reading, with its price when there is one."""
    if self._last_at is None or ("power_in" not in grid and "power_out" not in grid):
      return
    hours = min(at - self._last_at, self._numbers["max_gap"]) / 3600
    if hours <= 0:
      return
    imported, exported = max(0.0, grid.get("power_in", 0.0)) * hours, max(0.0, grid.get("power_out", 0.0)) * hours
    totals = self._electricity
    totals["import_kwh"] += imported
    totals["export_kwh"] += exported
    if version is None:
      totals["unpriced_kwh"] += imported + exported
    else:
      totals["variable"] += imported * electricity_import_price(version, low) - exported * electricity_export_price(version, low)

  def _count_gas(self, client: Entities, at: float, version: Any, kwh_per_m3: float) -> None:
    """Add the growth of the gas meter since the previous reading, with its price when there is one."""
    if not self._gas:
      return
    reading = client.get_float(self._gas)
    if reading is None:
      return
    previous, self._last_gas = self._last_gas, reading
    if previous is not None and reading < previous:
      self._logger.warning("%s: the gas meter went back from %s to %s; that span is not counted", self.name, previous, reading)
      return
    if previous is None:
      return
    cubic = reading - previous
    kwh = cubic * kwh_per_m3
    totals = self._gas_totals
    totals["m3"] += cubic
    totals["kwh"] += kwh
    if version is None or kwh_per_m3 <= 0:
      totals["unpriced_kwh"] += kwh
    else:
      totals["variable"] += kwh * gas_price(version)

  def _to_state(self) -> dict[str, Any]:
    """Return the sums as a JSON-compatible mapping."""
    return {"day": self._day, "electricity": dict(self._electricity), "gas": dict(self._gas_totals), "last_gas": self._last_gas}

  def _restore(self, state: Any, today: str) -> None:
    """Restore the saved sums when they belong to today; the gas meter reading is kept in any case."""
    if not isinstance(state, dict):
      self._logger.info("%s starts empty; no valid stored totals", self.name)
      return
    last_gas = state.get("last_gas")
    self._last_gas = float(last_gas) if is_number(last_gas) else None
    if state.get("day") != today:
      return
    for target, name, keys in ((self._electricity, "electricity", ELECTRICITY_KEYS), (self._gas_totals, "gas", GAS_KEYS)):
      saved = state.get(name)
      if isinstance(saved, dict):
        target.update({key: float(saved[key]) for key in keys if is_number(saved.get(key), minimum=0)})
    self._day = today
