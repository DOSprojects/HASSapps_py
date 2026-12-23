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
from typing import Any, ClassVar

# OWN MODULES
from core import AppContext

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore
from .plan import Pack, Plan, build_slots, plan


# =============================================================================
# BATTERY PLAN CALCULATOR CLASS
# =============================================================================
class BatteryPlan(Rule):
  """Plan the grid charging of the batteries.

  Attributes:
    _OPTIONS: Option keys accepted by this calculator.
    _NAMES: Internal. Default input names by role.
    _SLOT_S: Internal. Number of seconds in one hourly slot.
    _names: Internal. Configured input names by role.
    _hours: Internal. Number of hourly slots to project.
    _efficiency: Internal. Fraction of grid charging stored in the battery."""

  _NAMES: ClassVar[dict[str, str]] = {"measurements": "measurements", "profile": "home_profile", "forecast": "solar_forecast", "tariff": "tariff"}
  _SLOT_S: ClassVar[int] = 3600
  _OPTIONS: ClassVar[frozenset[str]] = frozenset({"hours", "efficiency", *_NAMES})

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An input or an option is invalid."""
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    self._names = {key: str(self._options.get(key, default)) for key, default in self._NAMES.items()}
    for key, name in self._names.items():
      if name not in self.config.input:
        problems.append(f"{where}.input: {name} is needed ({key})")
    hours = self._options.get("hours", 24)
    if isinstance(hours, bool) or not isinstance(hours, int) or hours < 1:
      problems.append(f"{where}.options.hours: must be a whole number of at least 1")
      hours = 24
    efficiency = self._options.get("efficiency", 0.9)
    if isinstance(efficiency, bool) or not isinstance(efficiency, (int, float)) or not math.isfinite(efficiency) or not 0 < efficiency <= 1:
      problems.append(f"{where}.options.efficiency: must be a number above 0 and at most 1")
      efficiency = 0.9
    if problems:
      raise ValueError("; ".join(problems))
    self._hours = hours
    self._efficiency = float(efficiency)

  def _run(self, state: PipelineState) -> None:
    """Store the plan and the target of the slot that covers now.

    Args:
      state: Run state of the tick, shared with the other rules."""
    measured, profile, forecast, tariff = self._read_inputs_or_stop(*(self._names[key] for key in ("measurements", "profile", "forecast", "tariff")))
    now = int(self._at)
    found = Pack.from_batteries(self._model.devices, measured["values"], self._efficiency)
    result: Plan | None = None
    if found is not None:
      source = forecast["source"] if forecast["current"] else None
      slots = build_slots(now, self._hours, profile["source"], source, tariff["schedule"], self.ctx.store.local_time)
      result = plan(found[1], found[0], slots) if slots else None
    self._store_result({"plan": result, "target": self._target(result, now)})

  @staticmethod
  def _target(result: Plan | None, now: int) -> dict[str, Any] | None:
    """Return the target of the plan slot that covers now, None when there is no plan or no slot covers now.

    Args:
      result: Battery projection, or ``None`` when no projection is available.
      now: Current Unix timestamp in seconds."""
    slots = result.slots if result else ()
    for index, slot in enumerate(slots):
      end = slots[index + 1].start if index + 1 < len(slots) else slot.start + BatteryPlan._SLOT_S
      if slot.start <= now < end:
        return {"mode": "charge", "kw": slot.charge * BatteryPlan._SLOT_S / (end - slot.start)} if slot.charge > 0 else {"mode": "auto", "kw": 0.0}
    return None
