"""Ledger: running grid cost and savings per day and month.

Public API:

  - ``Totals``: the sums of grid energy and costs for one calendar day or month:

    - ``to_state()``: the sums as a JSON-compatible mapping
    - ``from_state(state)``: restore totals from a mapping, using zero for missing or non-finite fields
  - ``CostLedger``: accumulates power readings into current-day and current-month totals:

    - ``add(moment, grid_in, grid_out, home, pv, import_price, export_price)``: integrate one power reading over the interval since the previous reading
    - ``to_state()``: the ledger as a JSON-compatible mapping
    - ``load_state(state, moment)``: restore serialized totals that belong to the supplied current day and month

Behavior:

  - It integrates powers over the time between two readings.
  - The cost is the import energy times the import price minus the export energy times the export price.
  - The savings compare it with a home without battery, and with a home without PV and battery.
  - Energy without a price is counted apart in ``unpriced_kwh``, never as free.
  - Powers are in kW, energies in kWh and prices per kWh.
  - A negative power counts as 0: a reading of the wrong sign adds no energy and does not reduce a total.
  - A reading that is missing or not finite adds nothing for that interval; the caller logs it.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any, ClassVar

# OWN MODULES
from core.utils import is_number


# =============================================================================
# COST LEDGER
# =============================================================================
@dataclass
class Totals:
  """Sums of grid energy and costs for one calendar day or month.

  Attributes:
    FIELDS: ClassVar. Dataclass field names accepted when restoring totals.
    import_kwh: Energy imported from the grid, in kWh.
    export_kwh: Energy exported to the grid, in kWh.
    home_kwh: Household energy consumption, in kWh.
    pv_kwh: PV energy production, in kWh.
    unpriced_kwh: Grid energy whose price was unavailable, in kWh.
    cost: Import cost minus export income, in the configured currency.
    savings_pv: Savings attributable to PV compared with no PV or battery.
    savings_battery: Savings attributable to the battery compared with no battery.
  """

  FIELDS: ClassVar[tuple[str, ...]] = ("import_kwh", "export_kwh", "home_kwh", "pv_kwh", "unpriced_kwh", "cost", "savings_pv", "savings_battery")

  import_kwh: float = 0.0
  export_kwh: float = 0.0
  home_kwh: float = 0.0
  pv_kwh: float = 0.0
  unpriced_kwh: float = 0.0
  cost: float = 0.0
  savings_pv: float = 0.0
  savings_battery: float = 0.0

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def to_state(self) -> dict[str, float]:
    """Return the sums as a JSON-compatible mapping.

    Returns:
      dict[str, float]: Sum per field.
    """
    return {field.name: getattr(self, field.name) for field in fields(self)}

  @classmethod
  def from_state(cls, state: Any) -> Totals:
    """Restore totals from a mapping, using zero for missing or non-finite fields.

    Args:
      state: Previously serialized totals mapping.

    Returns:
      A totals instance populated with valid numeric fields.
    """
    values = state if isinstance(state, Mapping) else {}
    return cls(**{name: float(values[name]) if is_number(values.get(name)) else 0.0 for name in cls.FIELDS})


class CostLedger:
  """Accumulate power readings into current-day and current-month energy and cost totals.

  Attributes:
    max_gap: Maximum interval counted between readings, in seconds.
    day: Totals for the current local calendar day.
    month: Totals for the current local calendar month.
    _day_key: Internal. Calendar-day key currently represented by ``day``.
    _month_key: Internal. Calendar-month key currently represented by ``month``.
    _last: Internal. Timestamp of the previous reading.
  """

  def __init__(self, max_gap: int = 300) -> None:
    """Create an empty daily and monthly ledger.

    Args:
      max_gap: Longest interval in seconds that a reading may represent; longer gaps are ignored.
    """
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
    """Integrate one power reading over the interval since the previous reading.

    A calendar change resets the affected totals before integration. Missing or non-finite power only advances the reading clock.

    Args:
      moment: Local timestamp of the reading.
      grid_in: Power imported from the grid, in kW.
      grid_out: Power exported to the grid, in kW.
      home: Household consumption power, in kW.
      pv: PV production power, in kW.
      import_price: Import price per kWh, or None when unavailable.
      export_price: Export price per kWh, or None when unavailable.

    Returns:
      True when a calendar-day or calendar-month rollover reset totals.
    """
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
    """Reset day and month totals when the timestamp enters a new calendar period.

    Args:
      moment: Local timestamp used to determine the calendar keys.

    Returns:
      True when an existing day or month total was rolled over.
    """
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
    """Return the ledger as a JSON-compatible mapping.

    Returns:
      dict[str, Any]: Day and month keys and totals.
    """
    return {"day_key": self._day_key, "month_key": self._month_key, "day": self.day.to_state(), "month": self.month.to_state()}

  def load_state(self, state: Any, moment: datetime) -> bool:
    """Restore serialized totals that belong to the supplied current day and month.

    Args:
      state: Mapping previously returned by ``to_state``.
      moment: Current local timestamp.

    Returns:
      True when the stored structure is usable; invalid structure leaves the ledger empty.
    """
    if not isinstance(state, Mapping) or not isinstance(state.get("day_key"), str) or not isinstance(state.get("month_key"), str):
      return False
    if state["month_key"] == moment.strftime("%Y-%m"):
      self.month, self._month_key = Totals.from_state(state.get("month")), state["month_key"]
    if state["day_key"] == moment.strftime("%Y-%m-%d"):
      self.day, self._day_key = Totals.from_state(state.get("day")), state["day_key"]
    return True


