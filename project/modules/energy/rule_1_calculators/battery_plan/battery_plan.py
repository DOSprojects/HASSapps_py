"""Calculator ``battery_plan``: project the batteries over the next hours.

Plans the charge of the batteries over a horizon. The batteries count as one pack (see ``plan.py``).
Nothing is executed; an arbitrator such as ``plan_charge`` acts on the target.

Public API:

  - ``BatteryPlan``: the ``Rule`` that plans. Its result is:

    ::

      {
        "plan": Plan or None,
        "target": {"mode": "charge" or "auto", "kw": float} or None,
      }

    - ``plan``: the projection of the batteries as one pack over ``hours`` hours:

      - ``slots``: for each time slot its start, the stored energy at its end (kWh),
        the net grid energy (kWh, negative is export) and the grid energy used to charge (kWh)
      - ``cost``: the total energy cost, None when a price is missing
      - ``charge_hours``: the start times of the slots with grid charging

      There is no plan while no battery has a known level, the profile has no data yet,
      or the PV forecast is stale.
    - ``target``: what to do in the slot that covers now, None without a plan:

      - ``{"mode": "charge", "kw": x}``: charge from the grid with ``x`` kW
      - ``{"mode": "auto", "kw": 0.0}``: no grid charging, the battery follows PV and home

      ``plan_charge`` acts on it.

Settings:

  - ``hours``: the horizon, at least 1 (default 24).
  - ``efficiency``: above 0 up to 1 (default 0.9).
  - ``profile_sensor``: the sensor of the ``aggregate`` input that has a ``profile_weeks`` profile, the expected home load (required).
  - ``profile_input``, ``forecast_input``, ``tariff_input``, ``measurements_input``: the input names below.

Behavior:

  - All four inputs must be in ``input``. The names of the calculators it reads are set by the ``<role>_input`` settings, all required except ``measurements_input``,
    which defaults to ``measurements``:

    - ``profile_input``
    - ``forecast_input``
    - ``tariff_input``
    - ``measurements_input``
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from core.utils import is_number

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule
from .plan import Pack, Plan, build_slots, plan


# =============================================================================
# BATTERY PLAN CALCULATOR CLASS
# =============================================================================
class BatteryPlan(Rule):
  """Plan the grid charging of the batteries.

  Attributes:
    _SETTINGS: Setting keys accepted by this calculator.
    _NAMES: Internal. Input roles; the settings ``<role>_input`` name the quantity of each, except ``measurements``, which defaults.
    _SLOT_S: Internal. Number of seconds in one hourly slot.
    _names: Internal. Configured input names by role.
    _sensor: Internal. Name of the profile sensor.
    _hours: Internal. Number of hourly slots to project.
    _efficiency: Internal. Fraction of grid charging stored in the battery.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _NAMES: ClassVar[tuple[str, ...]] = ("measurements", "profile", "forecast", "tariff")
  _SLOT_S: ClassVar[int] = 3600
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"hours", "efficiency", "profile_sensor", *Rule.setting_keys(_NAMES)})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An input or a setting is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    self._names = self._resolve_names(self._NAMES)
    for key, name in self._names.items():
      if name not in self.config.input:
        problems.append(f"{where}.input: {name} is needed ({key})")
    hours = self._settings.get("hours", 24)
    if not is_number(hours, integer=True, minimum=1):
      problems.append(f"{where}.settings.hours: must be a whole number of at least 1")
      hours = 24
    efficiency = self._settings.get("efficiency", 0.9)
    if not is_number(efficiency, above=0, maximum=1):
      problems.append(f"{where}.settings.efficiency: must be a number above 0 and at most 1")
      efficiency = 0.9
    self._sensor = self._required_name("profile_sensor")
    if problems:
      raise ValueError("; ".join(problems))
    self._hours = hours
    self._efficiency = float(efficiency)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Store the plan and the target of the slot that covers now.

    Args:
      state: Run state of the tick, shared with the other rules.
    """
    measured, profile, forecast, tariff = self._read_inputs_or_stop(*(self._names[key] for key in ("measurements", "profile", "forecast", "tariff")))
    now = int(self._at)
    found = Pack.from_batteries(self._model.devices, measured["values"], self._efficiency)
    result: Plan | None = None
    if found is not None:
      source = forecast["source"] if forecast["current"] else None
      slots = build_slots(now, self._hours, profile[self._sensor]["profile"], source, tariff["schedule"], self.ctx.store.local_time)
      result = plan(found[1], found[0], slots) if slots else None
    self._store_result({"plan": result, "target": self._target(result, now)})

  def snapshot(self, level: str = "info") -> dict[str, Any] | None:
    """Return the target and the cost and charge hours of the plan, and at ``debug`` level the whole plan with its slots.

    Args:
      level: ``info`` or ``debug``.

    Returns:
      dict[str, Any] | None: The report, or None without a result.
    """
    report = super().snapshot(level)
    plan_result = report["plan"] if report else None
    if report is None or level == "debug" or plan_result is None:
      return report
    return {"target": report["target"], "plan": {"cost": plan_result.cost, "charge_hours": plan_result.charge_hours}}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @staticmethod
  def _target(result: Plan | None, now: int) -> dict[str, Any] | None:
    """Return the target of the plan slot that covers now, None when there is no plan or no slot covers now.

    Args:
      result: Battery projection, or ``None`` when no projection is available.
      now: Current Unix timestamp in seconds.

    Returns:
      dict[str, Any] | None: Mode and power in kW of the covering slot, or None.
    """
    slots = result.slots if result else ()
    for index, slot in enumerate(slots):
      end = slots[index + 1].start if index + 1 < len(slots) else slot.start + BatteryPlan._SLOT_S
      if slot.start <= now < end:
        return {"mode": "charge", "kw": slot.charge * BatteryPlan._SLOT_S / (end - slot.start)} if slot.charge > 0 else {"mode": "auto", "kw": 0.0}
    return None
