"""Arbitrator ``surplus_loads``: use the solar surplus to switch loads.

Reads the arbitrator ``peak_guard`` and comes after it, so it is the last arbitrator that an actor reads.

Public API:

  - ``SurplusLoads``: the ``Rule`` that decides. Its result has the shape of the ``peak_guard`` result:

    ::

      {
        "reason", "actions", "active", "peak", "limit", "hold_until", "load_off_ts",
      }

    - The verbs of its actions (a load, ``target`` in kW):

      - ``on``
      - ``set``
    - The reason is the one of the guard, or:

      - ``surplus_on``
      - ``surplus_set``
      - ``no_change``
      - ``no_loads``

Settings:

  - Naming the inputs:

    - ``measurements`` (default ``measurements``)
    - ``surplus`` (default ``solar_surplus``)
    - ``guard`` (default ``peak_guard``)
  - Tuning:

    - ``charge_min``: kW, 0.1; the smallest power change sent to a modulated load.
    - ``surplus_on_margin``: kW, 0.1; surplus kept free when a load is switched on.
    - ``surplus_min_off_s``: 300; a load setting ``min_off_s`` overrides it.

Behavior:

  - While the guard is active, blocked or in its tactical hold, the guard decides:
    this rule passes the guard result on (with the reason ``tactical_hold`` in the hold)
    and switches nothing.
  - Otherwise the batteries take the surplus first.
    A surplus raises running modulated loads and switches on loads in priority order.
  - A load that was switched off by the guard or by this rule stays off for its minimum off time.
  - The surplus is never negative (see ``solar_surplus``),
    so this rule never reduces or switches off a load;
    only the guard switches loads off.
  - All three inputs are required: the measurements, the ``solar_surplus`` calculator and the ``peak_guard`` arbitrator.
  - Topology: a load takes part when its ``functions`` list holds ``consumer_ctrl``
    and ``consumer_surplus``, and its ``settings`` hold ``power_in_max`` (the power when on).
    With ``power_in_min`` as well it is modulated: its power can be set between the two.
  - The optional ``priority`` (lower is served first, 0) orders the loads.
  - A battery and a solar device belong to the inverter named in their ``inverter`` key;
    the inverter needs ``power_in_max``,
    the battery ``power_in_max``, ``cap_pct_max``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, ClassVar

from core import AppContext
from core.utils import is_number

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule

# OWN MODULES
from ..charge_limits import ChargeLimits

# =============================================================================

# =============================================================================
# SURPLUS LOADS ARBITRATOR CLASS
# =============================================================================
class SurplusLoads(Rule):

  """Decide which loads use the solar surplus.

  Attributes:
    _EPS: Smallest meaningful power difference.
    _NUMBERS: Default numeric settings.
    _NAMES: Default input names.
    _SETTINGS: Setting keys the rule accepts.
    _names: Resolved input names.
    _numbers: Resolved numeric settings.
    _limits: Battery and inverter charging limits.
    _loads: Participating loads in priority order.
    _switch_ts: Timestamps when loads were switched on.

  """

  _EPS: ClassVar[float] = 0.05
  _NUMBERS: ClassVar[dict[str, float]] = {"charge_min": 0.1, "surplus_on_margin": 0.1, "surplus_min_off_s": 300}
  _NAMES: ClassVar[dict[str, str]] = {"measurements": "measurements", "surplus": "solar_surplus", "guard": "peak_guard"}

  _SETTINGS: ClassVar[frozenset[str]] = frozenset({*_NUMBERS, *_NAMES})

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule with no switch history.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An input, a setting or a device setting is invalid."""
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"arbitrators.{self.name}"
    problems: list[str] = []
    self._names = {key: str(self._settings.get(key, default)) for key, default in self._NAMES.items()}
    for key, name in self._names.items():
      if name not in self.config.input:
        problems.append(f"{where}.input: {name} is needed ({key})")
    self._numbers: dict[str, float] = {}
    for key, default in self._NUMBERS.items():
      value = self._settings.get(key, default)
      if not is_number(value, minimum=0):
        problems.append(f"{where}.settings.{key}: must be a number of at least 0")
        value = default
      self._numbers[key] = float(value)
    self._limits = ChargeLimits(self._model, where, problems)
    self._loads: list[tuple[float, str, dict[str, Any]]] = []
    self._read_loads(where, problems)
    if problems:
      raise ValueError("; ".join(problems))
    self._loads.sort(key=lambda item: item[:2])
    self._switch_ts: dict[str, int] = {}

  def _read_loads(self, where: str, problems: list[str]) -> None:
    """Collect the loads that take part.

    Args:
      where: Configuration path used in error messages.
      problems: List to which validation problems are appended."""
    for device, info in self._model.devices.items():
      config = info["config"]
      settings = config.get("settings") or {}
      if info["kind"] == "home" and {"consumer_ctrl", "consumer_surplus"} <= set(config.get("functions") or []):
        nominal = ChargeLimits.limit(f"{where}: load {device}", info, "power_in_max", problems)
        limits = {key: settings[key] for key in ("power_in_min", "priority", "min_off_s") if key in settings}
        self._loads.append((float(limits.get("priority", 0.0)), device, {"nominal": nominal, **limits}))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Decide the load actions of this tick.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: An input has no current result."""
    measured, surplus, guard = self._read_inputs_or_stop(*(self._names[key] for key in ("measurements", "surplus", "guard")))
    now = int(self._at)
    if guard["active"] or guard["reason"] == "manual_idle":
      self._store_result(guard)
      return
    if now < guard["hold_until"]:
      self._store_result({**guard, "reason": "tactical_hold"})
      return
    actions, reason = self._decide(measured["values"], surplus["surplus"], guard, now)
    self._store_result({**guard, "reason": reason, "actions": actions})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _decide(self, values: dict[str, dict[str, float]], surplus: float, guard: dict[str, Any], now: int) -> tuple[list[dict[str, Any]], str]:
    """Return the actions for the surplus that is left after the batteries and their reason.

    Args:
      values: Device measurements by device.
      surplus: Available solar surplus in kW.
      guard: Peak guard decision.
      now: Current timestamp in seconds.

    Returns:
      Load actions and their reason."""
    if not self._loads:
      return [], "no_loads"
    budget = surplus - self._battery_take(values, surplus)
    actions: list[dict[str, Any]] = []
    for _, load, limits in self._loads:
      power = self._load_power(values, load)
      if power > self._EPS:
        target = min(limits["nominal"], power + budget)
        if "power_in_min" in limits and target - power >= self._numbers["charge_min"]:
          actions.append({"device": load, "verb": "set", "target": target})
          budget -= target - power
        continue
      if not self._switch_allowed(load, limits, guard, now):
        continue
      need = limits.get("power_in_min", limits["nominal"])
      free = budget - self._numbers["surplus_on_margin"]
      if free >= need:
        target = min(limits["nominal"], free) if "power_in_min" in limits else need
        actions.append({"device": load, "verb": "on", "target": target})
        self._switch_ts[load] = now
        budget -= target
    return actions, ("surplus_on" if any(action["verb"] == "on" for action in actions) else "surplus_set") if actions else "no_change"

  def _switch_allowed(self, load: str, limits: dict[str, Any], guard: dict[str, Any], now: int) -> bool:
    """Tell whether the minimum off time of a load has passed since this rule switched it on or the guard switched it off.

    Args:
      load: Load id.
      limits: Load limits and settings.
      guard: Peak guard decision.
      now: Current timestamp in seconds.

    Returns:
      Whether the load may be switched on."""
    last = max(self._switch_ts.get(load, -1), guard["load_off_ts"].get(load, -1))
    if last < 0:
      return True
    minimum = limits.get("min_off_s", self._numbers["surplus_min_off_s"])
    return now - last >= minimum

  def _battery_take(self, values: dict[str, dict[str, float]], surplus: float) -> float:
    """Return the power the batteries take from the surplus: per inverter limited by its batteries and its input headroom.

    Args:
      values: Device measurements by device.
      surplus: Available solar surplus in kW.

    Returns:
      Power taken by batteries in kW."""
    take = 0.0
    for inverter in self._limits.in_max:
      take += self._limits.charge_cap(values, inverter, max(0.0, surplus - take))
    return take

  @staticmethod
  def _load_power(values: dict[str, dict[str, float]], load: str) -> float:
    """Return the consumption of a load in kW; a load declares it as ``power_in`` or ``power_out``.

    Args:
      values: Device measurements by device.
      load: Load id.

    Returns:
      Load consumption in kW."""
    reading = values.get(load, {})
    return max(0.0, reading.get("power_in", reading.get("power_out", 0.0)))
