"""Arbitrator ``peak_guard``: protect the quarter peak.

Protection starts when the predicted quarter average of the grid reaches ``enter`` and ends at or below ``release`` (hysteresis). Above the guard it
stops battery charging, then discharges the batteries, then switches off controllable loads, with at most ``max_fast_actions`` actions per tick.
Control is blocked while the balance mode is missing or ``manual_idle``.

It only decides. A commanding actor carries the actions out. Inputs (all three are required): the measurements, the ``peak_limit`` calculator and a
``quarterpeak_predict`` calculator that follows the grid. Options name them: ``measurements`` (default ``measurements``), ``limit`` (default
``peak_limit``), ``peak`` (default ``quarterpeak_grid``), ``grid`` (the grid device in that peak result, default ``grid``) and ``mode`` (the setting
with the balance mode, default ``mode``); and tune it: ``max_fast_actions`` (2), ``tactical_hold_s`` (120) and ``min_remaining_s`` (60). A load is
controllable when its ``functions`` list holds ``consumer_ctrl``; a battery and a solar device belong to the inverter named in their ``inverter`` key.

The result is ``{"reason", "actions", "active", "peak", "limit", "hold_until", "load_off_ts"}``. An action is ``{"device", "verb", "target"}`` with the
verb ``discharge``, ``idle`` (a battery group, ``target`` in kW) or ``off`` (a load). ``hold_until`` is the time until which the other rules wait
after an action (0 for none) and ``load_off_ts`` the time this rule last switched off each load. Without all inputs nothing is stored."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import Any

# OWN MODULES
from ...rule import Rule

# =============================================================================
# GLOBALS
# =============================================================================
QUARTER_S = 900
EPS = 0.05
NUMBERS = {"max_fast_actions": 2, "tactical_hold_s": 120, "min_remaining_s": 60}
NAMES = {"measurements": "measurements", "limit": "peak_limit", "peak": "quarterpeak_grid", "grid": "grid", "mode": "mode"}


# =============================================================================
# PEAK GUARD ARBITRATOR CLASS
# =============================================================================
class PeakGuard(Rule):
  """Decide the fast actions that keep the quarter peak under the guard."""

  OPTIONS = frozenset({*NUMBERS, *NAMES})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule with no protection active.

    Raises:
      ValueError: An input, an option or a device setting is invalid."""
    super().__init__(*args, **kwargs)
    where = f"arbitrators.{self.name}"
    problems: list[str] = []
    self.names = {key: str(self.options.get(key, default)) for key, default in NAMES.items()}
    for key in ("measurements", "limit", "peak"):
      if self.names[key] not in self.spec.input:
        problems.append(f"{where}.input: {self.names[key]} is needed ({key})")
    if self.names["mode"] not in self.model.settings:
      problems.append(f"{where}.options.mode: {self.names['mode']} is not in the settings")
    self.numbers: dict[str, float] = {}
    for key, default in NUMBERS.items():
      value = self.options.get(key, default)
      valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value >= (0 if key == "tactical_hold_s" else 1)
      if not valid or (key == "max_fast_actions" and value != int(value)):
        problems.append(f"{where}.options.{key}: must be a {'whole ' if key == 'max_fast_actions' else ''}number of at least {0 if key == 'tactical_hold_s' else 1}")
      self.numbers[key] = float(value) if valid else float(default)
    self.out_max: dict[str, float] = {}
    self.batteries: dict[str, tuple[str, float, float]] = {}
    self.solar: dict[str, list[str]] = {}
    self.loads: list[str] = []
    self._read_devices(where, problems)
    if problems:
      raise ValueError("; ".join(problems))
    self.active = False
    self.last_action_ts = 0
    self.off_ts: dict[str, int] = {}

  def _read_devices(self, where: str, problems: list[str]) -> None:
    """Collect the inverters, their batteries and solar devices, and the controllable loads."""
    for device, info in self.model.devices.items():
      if info["kind"] == "inverter":
        self.out_max[device] = self._limit(f"{where}: inverter {device}", info, "power_out_max", problems)
        self.solar[device] = []
    for device, info in self.model.devices.items():
      owner = info["config"].get("inverter")
      if info["kind"] == "solar" and owner in self.solar:
        self.solar[owner].append(device)
      elif info["kind"] == "battery":
        if owner not in self.out_max:
          problems.append(f"{where}: battery {device}: inverter {owner!r} is not an inverter of the topology")
          continue
        self.batteries[device] = (owner, self._limit(f"{where}: battery {device}", info, "power_out_max", problems), self._limit(f"{where}: battery {device}", info, "cap_pct_min", problems))
      elif info["kind"] == "home" and "consumer_ctrl" in (info["config"].get("functions") or []):
        self.loads.append(device)

  @staticmethod
  def _limit(where: str, info: dict[str, Any], key: str, problems: list[str]) -> float:
    """Return a numeric limit of the device ``settings``, 0 and a problem when it is missing."""
    value = (info["config"].get("settings") or {}).get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
      problems.append(f"{where}.settings.{key}: must be a number")
      return 0.0
    return float(value)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_tick(self, data: dict[str, Any]) -> None:
    """Decide the actions of this tick."""
    measured, limits, peaks = (self.read(self.names[key]) for key in ("measurements", "limit", "peak"))
    entry = None if peaks is None else peaks["peaks"].get(self.names["grid"])
    if measured is None or limits is None or entry is None:
      return
    now, values = int(data["at"]), measured["values"]
    peak = entry["result"].predict
    mode = measured["settings"].get(self.names["mode"])
    if mode is None or mode == "manual_idle":
      self.active = False
      self._decide(now, "manual_idle", [], peak, limits["limit"])
      return
    if not self.active and peak >= limits["enter"]:
      self.active = True
    elif self.active and peak <= limits["release"]:
      self.active = False
    if not self.active:
      self._decide(now, "below_threshold", [], peak, limits["limit"])
      return
    excess = peak - limits["guard"]
    if excess <= 0:
      self._decide(now, "watch", [], peak, limits["limit"])
      return
    remaining = excess * QUARTER_S / max(entry["duration_left"], self.numbers["min_remaining_s"])
    actions: list[dict[str, Any]] = []
    for inverter in self.out_max:
      remaining = self._unload_battery(values, inverter, remaining, actions)
    for load in self.loads:
      if remaining <= 0 or len(actions) >= self.numbers["max_fast_actions"]:
        break
      power = self._load_power(values, load)
      if power > EPS:
        actions.append({"device": load, "verb": "off", "target": 0.0})
        self.off_ts[load] = now
        remaining -= power
    if actions:
      self.last_action_ts = now
      self.logger.info("%s: %s, predicted %.3f kW above guard %.3f kW", self.name, [f"{a['device']} {a['verb']}" for a in actions], peak, limits["guard"])
    self._decide(now, "peak_protect" if actions else "no_capacity", actions, peak, limits["limit"])

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _decide(self, now: int, reason: str, actions: list[dict[str, Any]], peak: float, limit: float) -> None:
    """Store the decision of this tick."""
    hold = self.last_action_ts + int(self.numbers["tactical_hold_s"]) if self.last_action_ts else 0
    self.put({"reason": reason, "actions": actions, "active": self.active, "peak": peak, "limit": limit, "hold_until": hold, "load_off_ts": dict(self.off_ts)})

  def _unload_battery(self, values: dict[str, dict[str, float]], inverter: str, remaining: float, actions: list[dict[str, Any]]) -> float:
    """Add the action that stops the charging or raises the discharging of the batteries of one inverter; return the excess that is left."""
    if remaining <= 0 or len(actions) >= self.numbers["max_fast_actions"]:
      return remaining
    current_out = sum(self._battery_out(values, battery) for battery, (owner, _, _) in self.batteries.items() if owner == inverter)
    charging = sum(self._battery_in(values, battery) for battery, (owner, _, _) in self.batteries.items() if owner == inverter)
    capped = self._out_cap(values, inverter, current_out + remaining, current_out)
    gain_out = max(0.0, capped - current_out)
    if charging + gain_out <= EPS:
      return remaining
    actions.append({"device": inverter, "verb": "discharge" if gain_out > EPS else "idle", "target": capped if gain_out > EPS else 0.0})
    return remaining - (charging + gain_out)

  def _out_cap(self, values: dict[str, dict[str, float]], inverter: str, requested: float, current_out: float) -> float:
    """Limit a requested total discharge of one inverter by its batteries and its output headroom; the PV keeps priority."""
    available = 0.0
    for battery, (owner, power_max, soc_min) in self.batteries.items():
      soc = values.get(battery, {}).get("cap_pct")
      if owner == inverter and not (soc is not None and soc <= soc_min):
        available += power_max
    reading = values.get(inverter, {})
    output = max(0.0, reading["power_out"]) if "power_out" in reading else current_out + sum(max(0.0, values.get(pv, {}).get("power_out", 0.0)) for pv in self.solar[inverter])
    headroom = max(0.0, self.out_max[inverter] - output)
    return min(max(0.0, requested), available, headroom + current_out)

  @staticmethod
  def _battery_out(values: dict[str, dict[str, float]], battery: str) -> float:
    """Return the discharge of a battery in kW."""
    reading = values.get(battery, {})
    return max(0.0, reading["power_in_out"]) if "power_in_out" in reading else reading.get("power_out", 0.0)

  @staticmethod
  def _battery_in(values: dict[str, dict[str, float]], battery: str) -> float:
    """Return the charge of a battery in kW."""
    reading = values.get(battery, {})
    return max(0.0, -reading["power_in_out"]) if "power_in_out" in reading else reading.get("power_in", 0.0)

  @staticmethod
  def _load_power(values: dict[str, dict[str, float]], load: str) -> float:
    """Return the consumption of a load in kW; a load declares it as ``power_in`` or ``power_out``."""
    reading = values.get(load, {})
    return max(0.0, reading.get("power_in", reading.get("power_out", 0.0)))
