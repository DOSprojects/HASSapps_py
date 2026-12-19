"""Arbitrator ``surplus_loads``: use the solar surplus to switch loads.

It reads the arbitrator ``peak_guard`` and comes after it, so it is the last arbitrator that an actor reads. While the guard is active, blocked
or in its tactical hold, the guard decides: this rule passes the guard result on (with the reason ``tactical_hold`` in the hold) and switches
nothing. Otherwise the batteries take the surplus first. A surplus raises running modulated loads and switches on loads in priority order. A load that was
switched off by the guard or by this rule stays off for its minimum off time. The surplus is never negative (see ``solar_surplus``), so this rule
never reduces or switches off a load; only the guard switches loads off.

Inputs (all three are required): the measurements, the ``solar_surplus`` calculator and the ``peak_guard`` arbitrator. Options name them:
``measurements`` (default ``measurements``), ``surplus`` (default ``solar_surplus``) and ``guard`` (default ``peak_guard``); and tune it:
``charge_min`` (kW, 0.1; the smallest power change sent to a modulated load), ``surplus_on_margin`` (kW, 0.1; surplus kept free when a load is
switched on) and ``surplus_min_off_s`` (300; a load setting ``min_off_s`` overrides it).

A load takes part when its ``functions`` list holds ``consumer_ctrl`` and ``consumer_surplus`` and its ``settings`` hold ``power_in_max`` (the power
when on). With ``power_in_min`` as well it is modulated: its power can be set between the two. The optional ``priority`` (lower is served first, 0)
orders the loads. A battery and a solar device belong to the inverter named in their ``inverter`` key; the inverter needs ``power_in_max``, the
battery ``power_in_max`` and ``cap_pct_max``.

The result has the shape of the ``peak_guard`` result: ``{"reason", "actions", "active", "peak", "limit", "hold_until", "load_off_ts"}``. The verbs of
the actions of this rule are ``on`` and ``set`` (a load, ``target`` in kW). The reason is ``surplus_on``, ``surplus_set``,
``no_change`` or ``no_loads``, or the one of the guard."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import Any

# OWN MODULES
from ...plant import ChargePlant
from ...rule import Rule

# =============================================================================
# GLOBALS
# =============================================================================
EPS = 0.05
NUMBERS = {"charge_min": 0.1, "surplus_on_margin": 0.1, "surplus_min_off_s": 300}
NAMES = {"measurements": "measurements", "surplus": "solar_surplus", "guard": "peak_guard"}


# =============================================================================
# SURPLUS LOADS ARBITRATOR CLASS
# =============================================================================
class SurplusLoads(Rule):
  """Decide which loads use the solar surplus."""

  OPTIONS = frozenset({*NUMBERS, *NAMES})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule with no switch history.

    Raises:
      ValueError: An input, an option or a device setting is invalid."""
    super().__init__(*args, **kwargs)
    where = f"arbitrators.{self.name}"
    problems: list[str] = []
    self.names = {key: str(self.options.get(key, default)) for key, default in NAMES.items()}
    for key, name in self.names.items():
      if name not in self.spec.input:
        problems.append(f"{where}.input: {name} is needed ({key})")
    self.numbers: dict[str, float] = {}
    for key, default in NUMBERS.items():
      value = self.options.get(key, default)
      if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        problems.append(f"{where}.options.{key}: must be a number of at least 0")
        value = default
      self.numbers[key] = float(value)
    self.plant = ChargePlant(self.model, where, problems)
    self.loads: list[tuple[float, str, dict[str, Any]]] = []
    self._read_loads(where, problems)
    if problems:
      raise ValueError("; ".join(problems))
    self.loads.sort(key=lambda item: item[:2])
    self.switch_ts: dict[str, int] = {}

  def _read_loads(self, where: str, problems: list[str]) -> None:
    """Collect the loads that take part."""
    for device, info in self.model.devices.items():
      config = info["config"]
      settings = config.get("settings") or {}
      if info["kind"] == "home" and {"consumer_ctrl", "consumer_surplus"} <= set(config.get("functions") or []):
        nominal = ChargePlant.limit(f"{where}: load {device}", info, "power_in_max", problems)
        limits = {key: settings[key] for key in ("power_in_min", "priority", "min_off_s") if key in settings}
        self.loads.append((float(limits.get("priority", 0.0)), device, {"nominal": nominal, **limits}))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_tick(self, data: dict[str, Any]) -> None:
    """Decide the load actions of this tick."""
    measured, surplus, guard = (self.read(self.names[key]) for key in ("measurements", "surplus", "guard"))
    if measured is None or surplus is None or guard is None:
      return
    now = int(data["at"])
    if guard["active"] or guard["reason"] == "manual_idle":
      self.put(guard)
      return
    if now < guard["hold_until"]:
      self.put({**guard, "reason": "tactical_hold"})
      return
    actions, reason = self._decide(measured["values"], surplus["surplus"], guard, now)
    self.put({**guard, "reason": reason, "actions": actions})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _decide(self, values: dict[str, dict[str, float]], surplus: float, guard: dict[str, Any], now: int) -> tuple[list[dict[str, Any]], str]:
    """Return the actions for the surplus that is left after the batteries and their reason."""
    if not self.loads:
      return [], "no_loads"
    budget = surplus - self._battery_take(values, surplus)
    actions: list[dict[str, Any]] = []
    for _, load, limits in self.loads:
      power = self._load_power(values, load)
      if power > EPS:
        target = min(limits["nominal"], power + budget)
        if "power_in_min" in limits and target - power >= self.numbers["charge_min"]:
          actions.append({"device": load, "verb": "set", "target": target})
          budget -= target - power
        continue
      if not self._switch_allowed(load, limits, guard, now):
        continue
      need = limits.get("power_in_min", limits["nominal"])
      free = budget - self.numbers["surplus_on_margin"]
      if free >= need:
        target = min(limits["nominal"], free) if "power_in_min" in limits else need
        actions.append({"device": load, "verb": "on", "target": target})
        self.switch_ts[load] = now
        budget -= target
    return actions, ("surplus_on" if any(action["verb"] == "on" for action in actions) else "surplus_set") if actions else "no_change"

  def _switch_allowed(self, load: str, limits: dict[str, Any], guard: dict[str, Any], now: int) -> bool:
    """Tell whether the minimum off time of a load has passed since this rule switched it on or the guard switched it off."""
    last = max(self.switch_ts.get(load, -1), guard["load_off_ts"].get(load, -1))
    if last < 0:
      return True
    minimum = limits.get("min_off_s", self.numbers["surplus_min_off_s"])
    return now - last >= minimum

  def _battery_take(self, values: dict[str, dict[str, float]], surplus: float) -> float:
    """Return the power the batteries take from the surplus: per inverter limited by its batteries and its input headroom."""
    take = 0.0
    for inverter in self.plant.in_max:
      take += self.plant.charge_cap(values, inverter, max(0.0, surplus - take))
    return take

  @staticmethod
  def _load_power(values: dict[str, dict[str, float]], load: str) -> float:
    """Return the consumption of a load in kW; a load declares it as ``power_in`` or ``power_out``."""
    reading = values.get(load, {})
    return max(0.0, reading.get("power_in", reading.get("power_out", 0.0)))
