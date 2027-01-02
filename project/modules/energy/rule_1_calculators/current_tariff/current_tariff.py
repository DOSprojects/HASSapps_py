"""Calculator ``current_tariff``: the prices and the low-tariff flag of the moment.

Public API:

  - ``CurrentTariff``: the ``Rule`` that resolves the tariff. Its result is:

    ::

      {
        "import_price": per kWh or None when unknown,
        "export_price": per kWh or None when unknown,
        "low": the low flag,
        "schedule": the schedule itself for rules that look ahead (None without one),
      }

    - ``import_price``: the price to pay per kWh taken from the grid now.
    - ``export_price``: the price received per kWh fed into the grid now.
    - ``low``: True during the low (night) tariff.
      ``grid_charge`` uses it to charge only when electricity is cheap.
    - ``schedule``: the whole schedule, so a rule such as ``battery_plan``
      can ask for the prices of later hours.
    - A price is None when no schedule is configured or the moment is not covered by it;
      readers then treat the cost as unknown, not as zero.

Settings:

  - ``tariff``: the schedule (see ``schedule.py``), used only when there is no result of ``read_prices``.
    Without both there is no schedule and no prices.
  - ``low_value``: the meter reading that denotes low (default 1).
  - The datasource field holding that reading:

    - ``grid_device`` (required)
    - ``tariff_field`` (required)

Behavior:

  - The first input is the ``measurements``, the optional second input is the ``prices`` of ``read_prices``.
  - The prices come from ``read_prices``: the electricity version of the day, per kWh in EUR with VAT.
    The setting ``tariff`` is only a fallback.
  - The tariff is low when the reading equals ``low_value``;
    without a reading the schedule decides.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import ClassVar

# OWN MODULES
from core import AppContext

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...prices.pricing import PriceSchedule
from ...result_store import ResultStore
from ...rule import PipelineState, Rule
from .schedule import TariffSchedule


# =============================================================================
# TARIFF CALCULATOR CLASS
# =============================================================================
class CurrentTariff(Rule):
  """Give the prices and the tariff flag of the moment.

  Attributes:
    _SETTINGS: Setting keys accepted by this calculator.
    _low_value: Internal. Meter reading that denotes the low tariff.
    _device: Internal. Measurement device containing the tariff reading.
    _field: Internal. Datasource field containing the tariff reading.
    _schedule: Internal. Optional time-of-use schedule of the setting ``tariff``.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"tariff", "low_value", "grid_device", "tariff_field"})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and build the schedule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: a setting is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if not 1 <= len(self.config.input) <= 2:
      problems.append(f"{where}.input: needs the measurements and optionally the prices")
    self._low_value = self._settings.get("low_value", 1)
    if isinstance(self._low_value, bool) or not isinstance(self._low_value, (int, float)):
      problems.append(f"{where}.settings.low_value: must be a number")
    self._device, self._field = self._required_name("grid_device"), self._required_name("tariff_field")
    if self._field not in self._model.devices.get(self._device, {}).get("data", {}):
      problems.append(f"{where}.settings: {self._field} is not in the datasource of device {self._device}")
    self._schedule: TariffSchedule | None = None
    raw = self._settings.get("tariff")
    if raw is not None and not isinstance(raw, dict):
      problems.append(f"{where}.settings.tariff: must be a mapping")
    elif raw:
      try:
        self._schedule = TariffSchedule.from_config(raw)
      except ValueError as error:
        problems.append(f"{where}.settings.tariff: {error}")
    if problems:
      raise ValueError("; ".join(problems))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Store the prices and the flag of this tick.

    Args:
      state: Run state of the tick, shared with the other rules.
    """
    measured = self._read_input(self.config.input[0])
    reading = None if measured is None else measured["values"].get(self._device, {}).get(self._field)
    prices = self._read_input(self.config.input[1]) if len(self.config.input) > 1 else None
    schedule = PriceSchedule(prices) if prices else self._schedule
    current = schedule.at(self.ctx.store.local_time.timestamp_to_datetime(self._at)) if schedule else None
    low = reading == self._low_value if reading is not None else bool(current and current.low)
    self._store_result(
      {
        "import_price": current.import_price if current else None,
        "export_price": current.export_price if current else None,
        "low": low,
        "schedule": schedule,
      }
    )
