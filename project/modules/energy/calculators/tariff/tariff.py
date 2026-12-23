"""Calculator ``tariff``: the prices and the low-tariff flag of the moment.

Options: ``tariff``, the schedule (see ``schedule.py``; without it there is no schedule and no prices), and ``low_value``
(default 1), the meter reading that denotes low. ``device`` (default ``grid``) and ``field`` (default ``tariff``) select the
datasource field holding that reading.
Its one input is the ``measurements`` calculator.

The tariff is low when the reading equals ``low_value``; without a reading the schedule decides. The result is ``{"import_price", "export_price",
"low", "schedule"}``: prices per kWh or None when unknown, the low flag, and the schedule itself for rules that look ahead (None without one)."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import ClassVar

# OWN MODULES
from core import AppContext

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore
from .schedule import TariffSchedule


# =============================================================================
# TARIFF CALCULATOR CLASS
# =============================================================================
class Tariff(Rule):
  """Give the prices and the tariff flag of the moment.

  Attributes:
    _OPTIONS: Option keys accepted by this calculator.
    _low_value: Internal. Meter reading that denotes the low tariff.
    _device: Internal. Measurement device containing the tariff reading.
    _field: Internal. Datasource field containing the tariff reading.
    _schedule: Internal. Optional time-of-use schedule."""

  _OPTIONS: ClassVar[frozenset[str]] = frozenset({"tariff", "low_value", "device", "field"})

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and build the schedule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An option is invalid."""
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self._low_value = self._options.get("low_value", 1)
    if isinstance(self._low_value, bool) or not isinstance(self._low_value, (int, float)):
      problems.append(f"{where}.options.low_value: must be a number")
    self._device, self._field = str(self._options.get("device", "grid")), str(self._options.get("field", "tariff"))
    if self._field not in self._model.devices.get(self._device, {}).get("data", {}):
      problems.append(f"{where}.options: {self._field} is not in the datasource of device {self._device}")
    self._schedule: TariffSchedule | None = None
    raw = self._options.get("tariff")
    if raw is not None and not isinstance(raw, dict):
      problems.append(f"{where}.options.tariff: must be a mapping")
    elif raw:
      try:
        self._schedule = TariffSchedule.from_config(raw)
      except ValueError as error:
        problems.append(f"{where}.options.tariff: {error}")
    if problems:
      raise ValueError("; ".join(problems))

  def _run(self, state: PipelineState) -> None:
    """Store the prices and the flag of this tick.

    Args:
      state: Run state of the tick, shared with the other rules."""
    measured = self._read_input(self.config.input[0])
    reading = None if measured is None else measured["values"].get(self._device, {}).get(self._field)
    current = self._schedule.at(self.ctx.store.local_time.tstamp_to_dt(self._at)) if self._schedule else None
    low = reading == self._low_value if reading is not None else bool(current and current.low)
    self._store_result(
      {
        "import_price": current.import_price if current else None,
        "export_price": current.export_price if current else None,
        "low": low,
        "schedule": self._schedule,
      }
      )
