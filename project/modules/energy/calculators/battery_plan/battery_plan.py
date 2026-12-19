"""Calculator ``battery_plan``: project the batteries over the next hours.

Options: ``hours`` (default 24, at least 1), ``efficiency`` (default 0.9, above 0 up to 1), ``profile`` (default ``home_profile``), ``forecast``
(default ``solar_forecast``) and ``tariff`` (default ``tariff``), the names of the calculators it reads, and ``measurements`` (default
``measurements``). All four must be inputs. The batteries count as one pack; see ``plan.py``. Nothing is executed.

The result is ``{"plan": Plan or None, "target": {"mode": "charge" or "auto", "kw": float} or None}``. There is no plan while no battery has a known
level, the profile has no data yet, or the PV forecast is stale. ``target`` is the slot that covers now: ``charge`` with the grid power to
charge with, or ``auto``."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import Any

# OWN MODULES
from ...rule import Rule
from .plan import Pack, Plan, build_slots, plan

# =============================================================================
# GLOBALS
# =============================================================================
SLOT_S = 3600
NAMES = {"measurements": "measurements", "profile": "home_profile", "forecast": "solar_forecast", "tariff": "tariff"}


# =============================================================================
# BATTERY PLAN CALCULATOR CLASS
# =============================================================================
class BatteryPlan(Rule):
  """Plan the grid charging of the batteries."""

  OPTIONS = frozenset({"hours", "efficiency", *NAMES})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule.

    Raises:
      ValueError: An input or an option is invalid."""
    super().__init__(*args, **kwargs)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    self.names = {key: str(self.options.get(key, default)) for key, default in NAMES.items()}
    for key, name in self.names.items():
      if name not in self.spec.input:
        problems.append(f"{where}.input: {name} is needed ({key})")
    hours = self.options.get("hours", 24)
    if isinstance(hours, bool) or not isinstance(hours, int) or hours < 1:
      problems.append(f"{where}.options.hours: must be a whole number of at least 1")
      hours = 24
    efficiency = self.options.get("efficiency", 0.9)
    if isinstance(efficiency, bool) or not isinstance(efficiency, (int, float)) or not math.isfinite(efficiency) or not 0 < efficiency <= 1:
      problems.append(f"{where}.options.efficiency: must be a number above 0 and at most 1")
      efficiency = 0.9
    if problems:
      raise ValueError("; ".join(problems))
    self.hours = hours
    self.efficiency = float(efficiency)

  def on_tick(self, data: dict[str, Any]) -> None:
    """Store the plan and the target of the slot that covers now."""
    measured, profile, forecast, tariff = (self.read(self.names[key]) for key in ("measurements", "profile", "forecast", "tariff"))
    if measured is None or profile is None or forecast is None or tariff is None:
      return
    now = int(data["at"])
    found = Pack.from_batteries(self.model.devices, measured["values"], self.efficiency)
    result: Plan | None = None
    if found is not None:
      source = forecast["source"] if forecast["fresh"] else None
      slots = build_slots(now, self.hours, profile["source"], source, tariff["schedule"], self.ctx.store.local_time)
      result = plan(found[1], found[0], slots) if slots else None
    self.put({"plan": result, "target": self._target(result, now)})

  @staticmethod
  def _target(result: Plan | None, now: int) -> dict[str, Any] | None:
    """Return the target of the plan slot that covers now, None when there is no plan or no slot covers now."""
    slots = result.slots if result else ()
    for index, slot in enumerate(slots):
      end = slots[index + 1].start if index + 1 < len(slots) else slot.start + SLOT_S
      if slot.start <= now < end:
        return {"mode": "charge", "kw": slot.charge * SLOT_S / (end - slot.start)} if slot.charge > 0 else {"mode": "auto", "kw": 0.0}
    return None
