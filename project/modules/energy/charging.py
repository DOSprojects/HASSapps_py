"""Base of the arbitrators that charge the batteries: ``grid_charge`` and ``plan_charge``.

They come after the arbitrator that decides the loads and extend its result: a protection or hold of the earlier arbitrators passes through, otherwise
the charge actions of the inverters are added to its actions (loads and inverters are different devices); a device that already has an action keeps it.
Without charge actions the earlier result passes through unchanged.

Inputs (all must be in ``input``; the option names the input that holds it): ``previous`` (default ``surplus_loads``), ``measurements``, ``limit``
(default ``peak_limit``) and ``peak`` (default ``quarterpeak_grid``, as in ``peak_guard``), with ``grid`` (default ``grid``) for the device whose
peak counts. ``charge_min`` (default 0.1) is the smallest charge in kW and ``min_remaining_s`` (default 60) the shortest time left in the quarter
that the room under the guard is spread over."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import Any

# OWN MODULES
from .plant import ChargePlant
from .rule import Rule

# =============================================================================
# GLOBALS
# =============================================================================
QUARTER_S = 900
EPS = 0.05
NUMBERS = {"charge_min": 0.1, "min_remaining_s": 60}
NAMES = {"previous": "surplus_loads", "measurements": "measurements", "limit": "peak_limit", "peak": "quarterpeak_grid", "grid": "grid"}


# =============================================================================
# CHARGE ARBITRATOR BASE CLASS
# =============================================================================
class ChargeArbitrator(Rule):
  """Extend the result of the earlier arbitrator with charge actions."""

  EXTRA_NAMES: dict[str, str] = {}
  NOT_INPUT = ("grid",)

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule.

    Raises:
      ValueError: An input, an option or a device setting is invalid."""
    super().__init__(*args, **kwargs)
    where = f"arbitrators.{self.name}"
    problems: list[str] = []
    defaults = {**NAMES, **self.EXTRA_NAMES}
    self.names = {key: str(self.options.get(key, default)) for key, default in defaults.items()}
    for key, name in self.names.items():
      if key not in self.NOT_INPUT and name not in self.spec.input:
        problems.append(f"{where}.input: {name} is needed ({key})")
    self.numbers: dict[str, float] = {}
    for key, default in NUMBERS.items():
      value = self.options.get(key, default)
      if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        problems.append(f"{where}.options.{key}: must be a number of at least 0")
        value = default
      self.numbers[key] = float(value)
    self.plant = ChargePlant(self.model, where, problems)
    self.check(where, problems)
    if problems:
      raise ValueError("; ".join(problems))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_tick(self, data: dict[str, Any]) -> None:
    """Add the charge actions of this tick to the earlier result."""
    previous, measured, limits, peaks = (self.read(self.names[key]) for key in ("previous", "measurements", "limit", "peak"))
    entry = None if peaks is None else peaks["peaks"].get(self.names["grid"])
    if previous is None or measured is None or limits is None or entry is None:
      return
    now = int(data["at"])
    if previous["active"] or previous["reason"] in ("manual_idle", "tactical_hold") or now < previous["hold_until"]:
      self.put(previous)
      return
    room = max(0.0, limits["guard"] - entry["result"].predict) * QUARTER_S / max(entry["duration_left"], self.numbers["min_remaining_s"])
    actions, reason = self.decide(measured, room, now)
    taken = {action["device"] for action in previous["actions"]}
    actions = [action for action in actions if action["device"] not in taken]
    if reason is None or not actions:
      self.put(previous)
      return
    self.put({**previous, "reason": reason, "actions": [*previous["actions"], *actions]})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Methods for the subclasses
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def check(self, where: str, problems: list[str]) -> None:
    """Record the problems of the options of the subclass."""

  def decide(self, measured: dict[str, Any], room: float, now: int) -> tuple[list[dict[str, Any]], str | None]:
    """Return the charge actions and their reason, or no reason to leave the earlier result as it is.

    Args:
      measured: The ``measurements`` result.
      room: The grid power in kW that may be added now without passing the guard.
      now: Current timestamp in seconds."""
    raise NotImplementedError

  def charge(self, values: dict[str, dict[str, float]], wanted: float, stop: bool = False) -> list[dict[str, Any]]:
    """Return the charge actions that spread a total charge in kW over the inverters, in topology order.

    With ``stop``, an inverter that gets no charge but whose batteries are charging gets an ``idle`` action."""
    actions: list[dict[str, Any]] = []
    for inverter in self.plant.in_max:
      cap = self.plant.charge_cap(values, inverter, wanted)
      if cap >= self.numbers["charge_min"]:
        actions.append({"device": inverter, "verb": "charge", "target": cap})
        wanted -= cap
      elif stop and self.plant.charging(values, inverter) > EPS:
        actions.append({"device": inverter, "verb": "idle", "target": 0.0})
    return actions
