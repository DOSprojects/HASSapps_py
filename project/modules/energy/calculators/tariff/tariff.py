"""Calculator ``tariff``: the prices and the low-tariff flag of the moment.

Options: ``tariff``, the schedule (see ``schedule.py``; without it there is no schedule and no prices), ``low_value`` (default 1), the value of the
meter's tariff reading that means low, ``device`` (default ``grid``) and ``field`` (default ``tariff``), the datasource field that holds that reading.
Its one input is the ``measurements`` calculator.

The tariff is low when the reading equals ``low_value``; without a reading the schedule decides. The result is ``{"import_price", "export_price",
"low", "schedule"}``: prices per kWh or None when unknown, the low flag, and the schedule itself for rules that look ahead (None without one)."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any

# OWN MODULES
from ...rule import Rule
from .schedule import TariffSchedule


# =============================================================================
# TARIFF CALCULATOR CLASS
# =============================================================================
class Tariff(Rule):
  """Give the prices and the tariff flag of the moment."""

  OPTIONS = frozenset({"tariff", "low_value", "device", "field"})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule and build the schedule.

    Raises:
      ValueError: An option is invalid."""
    super().__init__(*args, **kwargs)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.spec.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self.low_value = self.options.get("low_value", 1)
    if isinstance(self.low_value, bool) or not isinstance(self.low_value, (int, float)):
      problems.append(f"{where}.options.low_value: must be a number")
    self.device, self.field = str(self.options.get("device", "grid")), str(self.options.get("field", "tariff"))
    if self.field not in self.model.devices.get(self.device, {}).get("data", {}):
      problems.append(f"{where}.options: {self.field} is not in the datasource of device {self.device}")
    self.schedule: TariffSchedule | None = None
    raw = self.options.get("tariff")
    if raw is not None and not isinstance(raw, dict):
      problems.append(f"{where}.options.tariff: must be a mapping")
    elif raw:
      try:
        self.schedule = TariffSchedule.from_config(raw)
      except ValueError as error:
        problems.append(f"{where}.options.tariff: {error}")
    if problems:
      raise ValueError("; ".join(problems))

  def on_tick(self, data: dict[str, Any]) -> None:
    """Store the prices and the flag of this tick."""
    measured = self.read(self.spec.input[0])
    reading = None if measured is None else measured["values"].get(self.device, {}).get(self.field)
    current = self.schedule.at(self.ctx.store.local_time.tstamp_to_dt(data["at"])) if self.schedule else None
    low = reading == self.low_value if reading is not None else bool(current and current.low)
    self.put(
      {
        "import_price": current.import_price if current else None,
        "export_price": current.export_price if current else None,
        "low": low,
        "schedule": self.schedule,
      }
    )
