"""Cost ledger: running grid cost and savings per day and month.

It integrates powers over the time between two readings. The cost is the import energy times the import price minus the export energy times the
export price. The savings compare it with a home without battery, and with a home without PV and battery. Energy without a price is counted apart in
``unpriced_kwh``, never as free. Powers are in kW, energies in kWh and prices per kWh."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any

FIELDS = ("import_kwh", "export_kwh", "home_kwh", "pv_kwh", "unpriced_kwh", "cost", "savings_pv", "savings_battery")



# =============================================================================
# COST LEDGER
# =============================================================================
@dataclass
class Totals:
  """Sums over a day or a month.

  Attributes:
    import_kwh: Energy taken from the grid.
    export_kwh: Energy fed to the grid.
    home_kwh: Energy used by the home.
    pv_kwh: Energy produced by PV.
    unpriced_kwh: Grid energy of readings without a price; it is not in the cost or the savings.
    cost: Import cost minus export income.
    savings_pv: Cost saved by the PV: the cost without PV and battery minus the cost without battery.
    savings_battery: Cost saved by the battery: the cost without battery minus the actual cost."""

  import_kwh: float = 0.0
  export_kwh: float = 0.0
  home_kwh: float = 0.0
  pv_kwh: float = 0.0
  unpriced_kwh: float = 0.0
  cost: float = 0.0
  savings_pv: float = 0.0
  savings_battery: float = 0.0

  def to_state(self) -> dict[str, float]:
    """Return the sums as a JSON-compatible mapping."""
    return {field.name: getattr(self, field.name) for field in fields(self)}

  @classmethod
  def from_state(cls, state: Any) -> Totals:
    """Return sums from a stored mapping; an unusable value gives zeros for that field."""
    values = state if isinstance(state, Mapping) else {}
    return cls(**{name: float(values[name]) if _is_number(values.get(name)) else 0.0 for name in FIELDS})


class CostLedger:
  """Running totals of the current day and month."""

  def __init__(self, max_gap: int = 300) -> None:
    """Create an empty ledger.

    Args:
      max_gap (int): Longest span in seconds that one reading stands for; a longer gap, for example a restart, is not counted."""
    self.max_gap = max_gap
    self.day = Totals()
    self.month = Totals()
    self._day_key: str | None = None
    self._month_key: str | None = None
    self._last: datetime | None = None

  def add(
    self,
    moment: datetime,
    grid_in: float | None,
    grid_out: float | None,
    home: float | None,
    pv: float | None,
    import_price: float | None,
    export_price: float | None,
  ) -> bool:
    """Count one reading over the time since the previous one.

    A day or month change starts new totals first. A reading with a missing or non-finite power only moves the clock.

    Args:
      moment (datetime): Local time of the reading.
      grid_in (float | None): Power taken from the grid.
      grid_out (float | None): Power fed to the grid.
      home (float | None): Home power.
      pv (float | None): PV power.
      import_price (float | None): Import price now, None when unknown.
      export_price (float | None): Export price now, None when unknown.

    Returns:
      bool: True when a day or month change reset totals."""
    rolled = self._roll(moment)
    previous, self._last = self._last, moment
    values = (grid_in, grid_out, home, pv)
    if previous is None or any(value is None or not math.isfinite(value) for value in values):
      return rolled
    span = (moment - previous).total_seconds()
    if span <= 0 or span > self.max_gap:
      return rolled
    hours = span / 3600
    taken, fed, used, produced = (max(0.0, value) * hours for value in values if value is not None)
    for totals in (self.day, self.month):
      totals.home_kwh += used
      totals.pv_kwh += produced
      totals.import_kwh += taken
      totals.export_kwh += fed
      if import_price is None or (fed > 0 and export_price is None):
        totals.unpriced_kwh += taken + fed
        continue
      price_out = export_price or 0.0
      actual = taken * import_price - fed * price_out
      net = used - produced
      without_battery = net * import_price if net > 0 else net * price_out
      totals.cost += actual
      totals.savings_battery += without_battery - actual
      totals.savings_pv += used * import_price - without_battery
    return rolled

  def _roll(self, moment: datetime) -> bool:
    """Start new totals when the day or month of the moment differs from the stored one."""
    day, month = moment.strftime("%Y-%m-%d"), moment.strftime("%Y-%m")
    rolled = False
    if month != self._month_key:
      rolled = self._month_key is not None
      self.month = Totals()
      self._month_key = month
    if day != self._day_key:
      rolled = rolled or self._day_key is not None
      self.day = Totals()
      self._day_key = day
    return rolled

  def to_state(self) -> dict[str, Any]:
    """Return the ledger as a JSON-compatible mapping."""
    return {"day_key": self._day_key, "month_key": self._month_key, "day": self.day.to_state(), "month": self.month.to_state()}

  def load_state(self, state: Any, moment: datetime) -> bool:
    """Restore totals from a stored mapping, keeping only those of the current day and month.

    Args:
      state (Any): Mapping from ``to_state``.
      moment (datetime): Local time now.

    Returns:
      bool: True when the state was usable; an unusable one leaves the ledger empty."""
    if not isinstance(state, Mapping) or not isinstance(state.get("day_key"), str) or not isinstance(state.get("month_key"), str):
      return False
    if state["month_key"] == moment.strftime("%Y-%m"):
      self.month, self._month_key = Totals.from_state(state.get("month")), state["month_key"]
    if state["day_key"] == moment.strftime("%Y-%m-%d"):
      self.day, self._day_key = Totals.from_state(state.get("day")), state["day_key"]
    return True


def _is_number(value: Any) -> bool:
  """Tell whether a value is a finite number and not a bool."""
  return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
