"""Charge arbitrator: base of the arbitrators that charge the batteries: ``grid_charge`` and ``plan_charge``.

These arbitrators come after the one that decides the loads and extend its result.

Public API:

  - ``ChargeArbitrator``: the base ``Rule``:

    - ``check(where, problems)``: record the problems of the settings of the subclass
    - ``decide(measured, room, now)``: the charge actions and their reason, or no reason to leave the earlier result as it is
    - ``charge(values, wanted, stop=False)``: the charge actions that spread a total charge in kW over the inverters, in topology order

Settings:

  - ``grid_device``: the device whose peak counts (required).
  - ``charge_min``: the smallest charge in kW (default 0.1).
  - ``min_remaining_s``: the shortest time left in the quarter over which the room under the guard is spread (default 60).
  - ``previous_input``, ``measurements_input``, ``limit_input`` and ``peak_input``: the names of the inputs, see Behavior.

Behavior:

  - A protection or hold of the earlier arbitrators passes through;
    otherwise the charge actions of the inverters are added to its actions
    (loads and inverters are different devices).
  - A device that already has an action keeps it.
  - Without charge actions the earlier result passes through unchanged.
  - All inputs must be in ``input``; the setting ``<role>_input`` selects which input holds it.
    Every name is required, except ``measurements_input``, which defaults to ``measurements``:

    - ``previous_input``: the earlier arbitrator.
    - ``measurements_input``: the measurements calculator.
    - ``limit_input``: the peak limit.
    - ``peak_input``: the quarter-peak calculator.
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

from ..model.config import RuleConfig
from ..model.model import EnergyModel
from ..result_store import ResultStore
from ..rule import Rule
from .charge_limits import ChargeLimits

# =============================================================================

# =============================================================================
# CHARGE ARBITRATOR BASE CLASS
# =============================================================================
class ChargeArbitrator(Rule):

  """Extend the result of the earlier arbitrator with charge actions.

  Attributes:
    _QUARTER_S: Length of a quarter-hour interval in seconds.
    _EPS: Smallest meaningful power difference.
    _NUMBERS: Default numeric settings.
    _NAMES: Input and setting roles; the settings ``<role>_input`` (for an input) or the role itself name them, except ``measurements``, which defaults.
    EXTRA_NAMES: Additional roles for a subclass.
    NOT_INPUT: Named settings that are not inputs.
    names: Resolved input and setting names.
    numbers: Resolved numeric settings.
    limits: Battery and inverter charging limits.

  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _QUARTER_S: ClassVar[int] = 900
  _EPS: ClassVar[float] = 0.05
  _NUMBERS: ClassVar[dict[str, float]] = {"charge_min": 0.1, "min_remaining_s": 60}
  _NAMES: ClassVar[tuple[str, ...]] = ("previous", "measurements", "limit", "peak", "grid_device")

  EXTRA_NAMES: ClassVar[tuple[str, ...]] = ()
  NOT_INPUT: ClassVar[tuple[str, ...]] = ("grid_device",)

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
      ValueError: An input, a setting or a device setting is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"arbitrators.{self.name}"
    problems: list[str] = []
    self.names = self._resolve_names((*self._NAMES, *self.EXTRA_NAMES))
    for key, name in self.names.items():
      if key not in self.NOT_INPUT and name not in self.config.input:
        problems.append(f"{where}.input: {name} is needed ({key})")
    self.numbers: dict[str, float] = {}
    for key, default in self._NUMBERS.items():
      value = self._settings.get(key, default)
      if not is_number(value, minimum=0):
        problems.append(f"{where}.settings.{key}: must be a number of at least 0")
        value = default
      self.numbers[key] = float(value)
    self.limits = ChargeLimits(self._model, where, problems, self._logger)
    self.check(where, problems)
    if problems:
      raise ValueError("; ".join(problems))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Add the charge actions of this tick to the earlier result.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: An input or the grid peak has no current result.
    """
    previous, measured, limits, peaks = self._read_inputs_or_stop(*(self.names[key] for key in ("previous", "measurements", "limit", "peak")))
    entry = peaks["peaks"].get(self.names["grid_device"])
    if entry is None:
      raise PipelineStop(f"no peak of {self.names['grid_device']}", StopType.SILENT)
    now = int(self._at)
    if previous["active"] or previous["reason"] in ("manual_idle", "tactical_hold") or now < previous["hold_until"]:
      self._store_result(previous)
      return
    room = max(0.0, limits["guard"] - entry["result"].predict) * self._QUARTER_S / max(entry["duration_left"], self.numbers["min_remaining_s"])
    actions, reason = self.decide(measured, room, now)
    taken = {action["device"] for action in previous["actions"]}
    actions = [action for action in actions if action["device"] not in taken]
    if reason is None or not actions:
      self._store_result(previous)
      return
    self._store_result({**previous, "reason": reason, "actions": [*previous["actions"], *actions]})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Methods for the subclasses
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def check(self, where: str, problems: list[str]) -> None:
    """Record the problems of the settings of the subclass.

    Args:
      where: Configuration path used in error messages.
      problems: List to which validation problems are appended.
    """

  def decide(self, measured: dict[str, Any], room: float, now: int) -> tuple[list[dict[str, Any]], str | None]:
    """Return the charge actions and their reason, or no reason to leave the earlier result as it is.

    Args:
      measured: The ``measurements`` result.
      room: The grid power in kW that may be added now without passing the guard.
      now: Current timestamp in seconds.

    Returns:
      Charge actions and their reason, or no actions and no reason.

    Raises:
      NotImplementedError: The subclass does not implement the decision.
    """
    raise NotImplementedError

  def charge(self, values: dict[str, dict[str, float]], wanted: float, stop: bool = False) -> list[dict[str, Any]]:
    """Return the charge actions that spread a total charge in kW over the inverters, in topology order.

    With ``stop``, an inverter that gets no charge but whose batteries are charging gets an ``idle`` action.

    Args:
      values: Device measurements by device.
      wanted: Total charge wanted in kW.
      stop: Whether to emit idle actions for charging inverters.

    Returns:
      Charge or idle actions in topology order.
    """
    actions: list[dict[str, Any]] = []
    for inverter in self.limits.in_max:
      cap = self.limits.charge_cap(values, inverter, wanted)
      if cap >= self.numbers["charge_min"]:
        actions.append({"device": inverter, "verb": "charge", "target": cap})
        wanted -= cap
      elif stop and self.limits.charging(values, inverter) > self._EPS:
        actions.append({"device": inverter, "verb": "idle", "target": 0.0})
    return actions
