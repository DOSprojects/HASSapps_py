"""Arbitrator ``quarterpeak_guard``: protect the quarter peak.

Keeps the predicted quarter average of the grid below the limit. It only decides; a commanding actor carries the actions out.

Public API:

  - ``QuarterpeakGuard``: the ``Rule`` that decides. Its result is:

    ::

      {"reason", "actions", "active", "peak", "limit", "hold_until", "load_off_ts"}

    - ``reason``: why the tick decided as it did:

      - ``manual_idle``: the balance mode is missing or ``manual_idle``, nothing is done
      - ``below_threshold``: protection is not active
      - ``watch``: active, but the prediction is not above the guard yet
      - ``peak_protect``: active and at least one action was taken
      - ``no_capacity``: active and above the guard, but no battery or load can help
    - ``actions``: the list of actions of this tick, empty for none.
      An action is ``{"device", "verb", "target"}``.
      The verb is ``discharge`` or ``idle`` (an inverter with batteries, ``target`` in kW)
      or ``off`` (a load, ``target`` 0).
    - ``active``: whether protection is active now (hysteresis between ``enter`` and ``release``).
    - ``peak``: the predicted quarter average of the grid, in kW.
    - ``limit``: the limit of ``quarterpeak_limit``, in kW.
    - ``hold_until``: the time until which the other rules wait after an action
      (Unix seconds, 0 for none).
    - ``load_off_ts``: the time this rule last switched off each load (device id to Unix seconds).

Settings:

  - Naming the inputs (all required except ``measurements_input``, which defaults to ``measurements``):

    - ``measurements_input``
    - ``limit_input``
    - ``peak_input``
    - ``grid_device``: the grid device in that peak result.
    - ``mode_entity``: the named entity with the balance mode.
  - Tuning:

    - ``max_fast_actions`` (2)
    - ``tactical_hold_s`` (120)
    - ``min_remaining_s`` (60)

Behavior:

  - Protection starts when the predicted quarter average of the grid reaches ``enter``
    and ends at or below ``release`` (hysteresis).
  - Above the guard it stops battery charging, then discharges the batteries,
    then switches off controllable loads,
    with at most ``max_fast_actions`` actions per tick.
  - Control is blocked while the balance mode is missing or ``manual_idle``.
  - A load is controllable when its ``functions`` list holds ``consumer_ctrl``.
    A battery and a solar device belong to the inverter named in their ``inverter`` key.
  - A battery without a level (``cap_pct``) is left out of the discharge and logged once as a warning while the reading is missing.
  - All three inputs are required: the measurements, the ``quarterpeak_limit`` calculator
    and a ``quarterpeak_predict`` calculator that follows the grid.
    Without all inputs nothing is stored.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, ClassVar

from core import AppContext
from core.utils import is_number

# OWN MODULES
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import Rule

# =============================================================================

# =============================================================================
# PEAK GUARD ARBITRATOR CLASS
# =============================================================================
class QuarterpeakGuard(Rule):

  """Decide the fast actions that keep the quarter peak under the guard.

  Attributes:
    _QUARTER_S: Length of a quarter-hour interval in seconds.
    _EPS: Smallest meaningful power difference.
    _NUMBERS: Default numeric settings.
    _NAMES: Input and setting roles; the settings ``<role>_input`` (for an input) or the role itself name them, except ``measurements``, which defaults.
    _SETTINGS: Setting keys the rule accepts.
    _names: Resolved input and setting names.
    _numbers: Resolved numeric settings.
    _out_max: Maximum inverter output by inverter.
    _batteries: Battery owner and limits by battery.
    _solar: Solar devices by inverter.
    _loads: Controllable load ids in topology order.
    _active: Whether protection is active.
    _last_action_ts: Timestamp of the last protective action.
    _off_ts: Timestamps when loads were switched off.

  """

  _QUARTER_S: ClassVar[int] = 900
  _EPS: ClassVar[float] = 0.05
  _NUMBERS: ClassVar[dict[str, float]] = {"max_fast_actions": 2, "tactical_hold_s": 120, "min_remaining_s": 60}
  _NAMES: ClassVar[tuple[str, ...]] = ("measurements", "limit", "peak", "grid_device", "mode")

  _SETTINGS: ClassVar[frozenset[str]] = frozenset({*_NUMBERS, *Rule.setting_keys(_NAMES)})

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule with no protection active.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An input, a setting or a device setting is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"arbitrators.{self.name}"
    problems: list[str] = []
    self._names = self._resolve_names(self._NAMES)
    for key in ("measurements", "limit", "peak"):
      if self._names[key] not in self.config.input:
        problems.append(f"{where}.input: {self._names[key]} is needed ({key})")
    if self._names["mode"] not in self._model.settings:
      problems.append(f"{where}.settings.mode_entity: {self._names['mode']} is not in the settings")
    self._numbers: dict[str, float] = {}
    for key, default in self._NUMBERS.items():
      value = self._settings.get(key, default)
      valid = is_number(value, minimum=0 if key == "tactical_hold_s" else 1)
      if not valid or (key == "max_fast_actions" and value != int(value)):
        kind = "whole " if key == "max_fast_actions" else ""
        minimum = 0 if key == "tactical_hold_s" else 1
        problems.append(f"{where}.settings.{key}: must be a {kind}number of at least {minimum}")
      self._numbers[key] = float(value) if valid else float(default)
    self._out_max: dict[str, float] = {}
    self._batteries: dict[str, tuple[str, float, float]] = {}
    self._solar: dict[str, list[str]] = {}
    self._loads: list[str] = []
    self._unknown: set[str] = set()
    self._read_devices(where, problems)
    if problems:
      raise ValueError("; ".join(problems))
    self._active = False
    self._last_action_ts = 0
    self._off_ts: dict[str, int] = {}

  def _read_devices(self, where: str, problems: list[str]) -> None:
    """Collect the inverters, their batteries and solar devices, and the controllable loads.

    Args:
      where: Configuration path used in error messages.
      problems: List to which validation problems are appended.
    """
    for device, info in self._model.devices.items():
      if info["kind"] == "inverter":
        self._out_max[device] = self._limit(f"{where}: inverter {device}", info, "power_out_max", problems)
        self._solar[device] = []
    for device, info in self._model.devices.items():
      owner = info["config"].get("inverter")
      if info["kind"] == "solar" and owner in self._solar:
        self._solar[owner].append(device)
      elif info["kind"] == "battery":
        if owner not in self._out_max:
          problems.append(f"{where}: battery {device}: inverter {owner!r} is not an inverter of the topology")
          continue
        power_max = self._limit(f"{where}: battery {device}", info, "power_out_max", problems)
        soc_min = self._limit(f"{where}: battery {device}", info, "cap_pct_min", problems)
        self._batteries[device] = (owner, power_max, soc_min)
      elif info["kind"] == "home" and "consumer_ctrl" in (info["config"].get("functions") or []):
        self._loads.append(device)

  @staticmethod
  def _limit(where: str, info: dict[str, Any], key: str, problems: list[str]) -> float:
    """Return a numeric limit of the device ``settings``, 0 and a problem when it is missing.

    Args:
      where: Configuration path used in error messages.
      info: Device configuration.
      key: Setting name to read.
      problems: List to which validation problems are appended.

    Returns:
      The numeric limit, or 0.0 when invalid.
    """
    value = (info["config"].get("settings") or {}).get(key)
    if not is_number(value):
      problems.append(f"{where}.settings.{key}: must be a number")
      return 0.0
    return float(value)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Decide the actions of this tick.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: An input or the grid peak has no current result.
    """
    measured, limits, peaks = self._read_inputs_or_stop(*(self._names[key] for key in ("measurements", "limit", "peak")))
    entry = peaks["peaks"].get(self._names["grid_device"])
    if entry is None:
      raise PipelineStop(f"no peak of {self._names['grid_device']}", StopType.SILENT)
    now, values = int(self._at), measured["values"]
    peak = entry["result"].predict
    mode = measured["settings"].get(self._names["mode"])
    if mode is None or mode == "manual_idle":
      self._active = False
      self._decide(now, "manual_idle", [], peak, limits["limit"])
      return
    if not self._active and peak >= limits["enter"]:
      self._active = True
    elif self._active and peak <= limits["release"]:
      self._active = False
    if not self._active:
      self._decide(now, "below_threshold", [], peak, limits["limit"])
      return
    excess = peak - limits["guard"]
    if excess <= 0:
      self._decide(now, "watch", [], peak, limits["limit"])
      return
    remaining = excess * self._QUARTER_S / max(entry["duration_left"], self._numbers["min_remaining_s"])
    actions: list[dict[str, Any]] = []
    for inverter in self._out_max:
      remaining = self._unload_battery(values, inverter, remaining, actions)
    for load in self._loads:
      if remaining <= 0 or len(actions) >= self._numbers["max_fast_actions"]:
        break
      power = self._load_power(values, load)
      if power > self._EPS:
        actions.append({"device": load, "verb": "off", "target": 0.0})
        self._off_ts[load] = now
        remaining -= power
    if actions:
      self._last_action_ts = now
      self._logger.info("%s: %s, predicted %.3f kW above guard %.3f kW", self.name, [f"{a['device']} {a['verb']}" for a in actions], peak, limits["guard"])
    self._decide(now, "peak_protect" if actions else "no_capacity", actions, peak, limits["limit"])

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _decide(self, now: int, reason: str, actions: list[dict[str, Any]], peak: float, limit: float) -> None:
    """Store the decision of this tick.

    Args:
      now: Current timestamp in seconds.
      reason: Decision reason.
      actions: Device actions.
      peak: Predicted grid peak.
      limit: Configured peak limit.
    """
    hold = self._last_action_ts + int(self._numbers["tactical_hold_s"]) if self._last_action_ts else 0
    result = {"reason": reason, "actions": actions, "active": self._active, "peak": peak, "limit": limit, "hold_until": hold, "load_off_ts": dict(self._off_ts)}
    self._store_result(result)

  def _unload_battery(self, values: dict[str, dict[str, float]], inverter: str, remaining: float, actions: list[dict[str, Any]]) -> float:
    """Add the action that stops the charging or raises the discharging of the batteries of one inverter; return the excess that is left.

    Args:
      values: Device measurements by device.
      inverter: Inverter to unload.
      remaining: Excess power still to remove.
      actions: List to which an action may be appended.

    Returns:
      Excess power still to remove.
    """
    if remaining <= 0 or len(actions) >= self._numbers["max_fast_actions"]:
      return remaining
    current_out = sum(self._battery_out(values, battery) for battery, (owner, _, _) in self._batteries.items() if owner == inverter)
    charging = sum(self._battery_in(values, battery) for battery, (owner, _, _) in self._batteries.items() if owner == inverter)
    capped = self._out_cap(values, inverter, current_out + remaining, current_out)
    gain_out = max(0.0, capped - current_out)
    if charging + gain_out <= self._EPS:
      return remaining
    actions.append({"device": inverter, "verb": "discharge" if gain_out > self._EPS else "idle", "target": capped if gain_out > self._EPS else 0.0})
    return remaining - (charging + gain_out)

  def _out_cap(self, values: dict[str, dict[str, float]], inverter: str, requested: float, current_out: float) -> float:
    """Limit a requested total discharge of one inverter by its batteries and its output headroom; the PV keeps priority.

    Args:
      values: Device measurements by device.
      inverter: Inverter to discharge.
      requested: Requested total discharge.
      current_out: Current battery output.

    Returns:
      Capped discharge in kW.
    """
    available = 0.0
    for battery, (owner, power_max, soc_min) in self._batteries.items():
      soc = values.get(battery, {}).get("cap_pct")
      if soc is None:
        if battery not in self._unknown:
          self._unknown.add(battery)
          self._logger.warning("%s: battery %s has no level (cap_pct), it is left out of the discharge", self.name, battery)
      else:
        self._unknown.discard(battery)
      if owner == inverter and soc is not None and soc > soc_min:
        available += power_max
    reading = values.get(inverter, {})
    solar_output = sum(max(0.0, values.get(pv, {}).get("power_out", 0.0)) for pv in self._solar[inverter])
    output = max(0.0, reading["power_out"]) if "power_out" in reading else current_out + solar_output
    headroom = max(0.0, self._out_max[inverter] - output)
    return min(max(0.0, requested), available, headroom + current_out)

  @staticmethod
  def _battery_out(values: dict[str, dict[str, float]], battery: str) -> float:
    """Return the discharge of a battery in kW.

    Args:
      values: Device measurements by device.
      battery: Battery id.

    Returns:
      Battery discharge in kW.
    """
    reading = values.get(battery, {})
    return max(0.0, reading["power_in_out"]) if "power_in_out" in reading else reading.get("power_out", 0.0)

  @staticmethod
  def _battery_in(values: dict[str, dict[str, float]], battery: str) -> float:
    """Return the charge of a battery in kW.

    Args:
      values: Device measurements by device.
      battery: Battery id.

    Returns:
      Battery charge in kW.
    """
    reading = values.get(battery, {})
    return max(0.0, -reading["power_in_out"]) if "power_in_out" in reading else reading.get("power_in", 0.0)

  @staticmethod
  def _load_power(values: dict[str, dict[str, float]], load: str) -> float:
    """Return the consumption of a load in kW; a load declares it as ``power_in`` or ``power_out``.

    Args:
      values: Device measurements by device.
      load: Load id.

    Returns:
      Load consumption in kW.
    """
    reading = values.get(load, {})
    return max(0.0, reading.get("power_in", reading.get("power_out", 0.0)))
