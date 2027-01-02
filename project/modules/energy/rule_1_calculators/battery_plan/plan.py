"""Plan: battery projection and grid-charge planning over the next hours.

``plan`` steps through time slots with the expected home power and PV power, follows the battery level, and picks the slots where
charging from the grid lowers the total cost. It is a pure calculation: it reads no sensors and executes nothing.

Public API:

  - ``Pack``: all batteries together:

    - ``from_batteries(devices, values, efficiency)``: combine the enabled batteries that have an ``energy`` capacity and a state of charge into one pack
  - ``Slot``: the expected situation in one time span.
  - ``PlannedSlot``: the result for one slot.
  - ``Plan``: the projection of the battery over the slots.
  - ``project(soc, pack, slots, grid_charge=None)``: follow the battery through the slots.
  - ``cost(slots, planned)``: the total cost of the grid energy, None when an import price is missing for a slot that imports.
  - ``plan(soc, pack, slots)``: project the battery and add the grid charging that lowers the cost.
  - ``build_slots(now, hours, profile, forecast, schedule, local_time)``: hourly slots from the current hour on, from the profile, the PV forecast and the tariff schedule.

Behavior:

  - Powers are in kW, energies in kWh and prices per kWh.
  - A slot is a span of ``hours`` hours; a positive grid energy is taken from the grid and a negative one is fed into it.
"""

# =============================================================================
# IMPORTS
# =============================================================================

# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# OWN MODULES
from core.utils import clamp
from core.utils_time import LocalTime

CHARGE_FRACTIONS = (1.0, 0.5, 0.25)
MIN_GAIN = 1e-6


@dataclass(frozen=True)
class Pack:
  """All batteries together.

  Attributes:
    min_kwh: Lowest allowed stored energy, in kWh.
    max_kwh: Highest allowed stored energy, in kWh.
    power_in: Maximum charge power, in kW.
    power_out: Maximum discharge power, in kW.
    efficiency: Fraction of input energy stored after charging losses.
  """

  min_kwh: float
  max_kwh: float
  power_in: float
  power_out: float
  efficiency: float = 0.9

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __post_init__(self) -> None:
    """Reject a pack that cannot be simulated.

    Raises:
      ValueError: The efficiency is outside (0, 1] or a limit is negative or inconsistent.peration cannot complete.
    """
    if not 0 < self.efficiency <= 1:
      raise ValueError("efficiency must be in (0, 1]")
    if self.min_kwh < 0 or self.max_kwh < self.min_kwh or self.power_in < 0 or self.power_out < 0:
      raise ValueError("pack limits must be non-negative and max_kwh at least min_kwh")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def from_batteries(cls, devices: Mapping[str, Mapping[str, Any]], values: Mapping[str, Mapping[str, float]], efficiency: float) -> tuple[Pack, float] | None:
    """Combine the enabled batteries that have an ``energy`` capacity and a state of charge into one pack.

    Args:
      devices: Model devices; the batteries are the ones of kind ``battery``.
      values: Readings per device.
      efficiency: Share of the charged energy that is stored.

    Returns:
      tuple[Pack, float] | None: The pack and its stored energy in kWh, None when no battery qualifies.
    """
    minimum = maximum = power_in = power_out = stored = 0.0
    found = False
    for device, info in devices.items():
      if info["kind"] != "battery":
        continue
      limits = info["config"].get("settings") or {}
      capacity = limits.get("energy")
      soc = values.get(device, {}).get("cap_pct")
      if not info["config"].get("enabled", True) or capacity is None or soc is None:
        continue
      found = True
      minimum += capacity * limits["cap_pct_min"] / 100
      maximum += capacity * limits["cap_pct_max"] / 100
      power_in += limits["power_in_max"]
      power_out += limits["power_out_max"]
      stored += capacity * soc / 100
    return (cls(minimum, maximum, power_in, power_out, efficiency), stored) if found else None


@dataclass(frozen=True)
class Slot:
  """Expected situation in one time span.

  Attributes:
    start: Unix timestamp in seconds at the start of the span.
    hours: Duration of the span, in hours.
    home: Expected household power, in kW.
    solar: Expected photovoltaic power, in kW.
    import_price: Price per kWh imported from the grid, or ``None``.
    export_price: Price per kWh exported to the grid, or ``None``.
  """

  start: int
  hours: float
  home: float
  solar: float
  import_price: float | None = None
  export_price: float | None = None


@dataclass(frozen=True)
class PlannedSlot:
  """Result for one slot.

  Attributes:
    start: Unix timestamp in seconds at the start of the span.
    soc: Stored energy at the end of the span, in kWh.
    grid: Net grid energy, in kWh; negative means export.
    charge: Grid energy used to charge the battery, in kWh.
  """

  start: int
  soc: float
  grid: float
  charge: float


@dataclass(frozen=True)
class Plan:
  """Projection of the battery over the slots.

  Attributes:
    slots: Projected result for each time slot.
    cost: Total energy cost, or ``None`` when a price is missing.
    charge_hours: Start timestamps of slots with planned grid charging.
  """

  slots: tuple[PlannedSlot, ...]
  cost: float | None
  charge_hours: tuple[int, ...]


def project(soc: float, pack: Pack, slots: Sequence[Slot], grid_charge: Mapping[int, float] | None = None) -> tuple[PlannedSlot, ...]:
  """Follow the battery through the slots.

  The battery takes PV above the home power and covers the home power above PV. In a slot with a grid charge it does not discharge.

  Args:
    soc: Stored energy now.
    pack: Battery limits.
    slots: Consecutive slots.
    grid_charge: Wanted grid energy for charging, by slot start.

  Returns:
    tuple[PlannedSlot, ...]: One result per slot.
  """
  wanted = grid_charge or {}
  level = clamp(soc, pack.min_kwh, pack.max_kwh)
  result = []
  for slot in slots:
    net = (slot.solar - slot.home) * slot.hours
    power_room = pack.power_in * slot.hours
    extra = wanted.get(slot.start, 0.0)
    grid = 0.0
    taken = 0.0
    if net > 0:
      charge = min(net, power_room, (pack.max_kwh - level) / pack.efficiency)
      level += charge * pack.efficiency
      power_room -= charge
      grid = -(net - charge)
    elif extra <= 0:
      out = min(-net, pack.power_out * slot.hours, level - pack.min_kwh)
      level -= out
      grid = -net - out
    else:
      grid = -net
    if extra > 0:
      taken = max(0.0, min(extra, power_room, (pack.max_kwh - level) / pack.efficiency))
      level += taken * pack.efficiency
      grid += taken
    result.append(PlannedSlot(slot.start, level, grid, taken))
  return tuple(result)


def cost(slots: Sequence[Slot], planned: Sequence[PlannedSlot]) -> float | None:
  """Return the total cost of the grid energy, None when an import price is missing for a slot that imports.

  Args:
    slots: Slots that were projected.
    planned: Their projection.

  Returns:
    float | None: Cost in the price unit.
  """
  total = 0.0
  for slot, result in zip(slots, planned, strict=True):
    if result.grid > 0:
      if slot.import_price is None:
        return None
      total += result.grid * slot.import_price
    else:
      total += result.grid * (slot.export_price or 0.0)
  return total


def plan(soc: float, pack: Pack, slots: Sequence[Slot]) -> Plan:
  """Project the battery and add the grid charging that lowers the cost.

  Slots are tried from the cheapest import price up. A charge, at full, half or quarter of the battery power, is kept when the
  total cost drops. Without an import price in every slot nothing is charged from the grid.

  Args:
    soc: Stored energy now.
    pack: Battery limits.
    slots: Consecutive slots.

  Returns:
    Plan: The projection with the planned grid charging.
  """
  best = project(soc, pack, slots)
  best_cost = cost(slots, best)
  wanted: dict[int, float] = {}
  if best_cost is not None and all(slot.import_price is not None for slot in slots):
    for slot in sorted(slots, key=lambda item: item.import_price or 0.0):
      for fraction in CHARGE_FRACTIONS:
        trial = project(soc, pack, slots, {**wanted, slot.start: pack.power_in * slot.hours * fraction})
        trial_cost = cost(slots, trial)
        if trial_cost is not None and trial_cost < best_cost - MIN_GAIN:
          wanted[slot.start] = pack.power_in * slot.hours * fraction
          best, best_cost = trial, trial_cost
          break
  return Plan(best, best_cost, tuple(item.start for item in best if item.charge > 0))


def build_slots(
  now: int,
  hours: int,
  profile: Any,
  forecast: Any,
  schedule: Any,
  local_time: LocalTime,
) -> list[Slot]:
  """Build hourly slots from the current hour on, from the profile, the PV forecast and the tariff schedule.

  The first slot ends at the next full hour. The list stops at the first slot without an expected home or PV power.

  Args:
    now: Current Unix timestamp in seconds.
    hours: Maximum number of slots.
    profile: Expected home power per hour of the week.
    forecast: PV forecast, None when there is none.
    schedule: Tariff schedule, None for unknown prices.
    local_time: Time zone context of the profile and the tariff schedule.

  Returns:
    list[Slot]: Consecutive slots, possibly empty.
  """
  slots: list[Slot] = []
  start = now
  for _ in range(hours):
    end = start - start % 3600 + 3600
    middle = (start + end) // 2
    home = profile.expected(local_time.timestamp_to_datetime(middle))
    solar = forecast.power_at(middle, now) if forecast else None
    if home is None or solar is None:
      break
    tariff = schedule.at(local_time.timestamp_to_datetime(middle)) if schedule else None
    slots.append(Slot(start, (end - start) / 3600, home, solar, tariff.import_price if tariff else None, tariff.export_price if tariff else None))
    start = end
  return slots
