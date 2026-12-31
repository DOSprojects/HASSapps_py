"""Arbitrator ``grid_charge``: charge the batteries from the solar surplus and, in the night tariff boost mode, from the grid.

Extends the result of the earlier arbitrator; see ``charge_arbitrator.py`` for the shared inputs, settings and rules.

Public API:

  - ``GridCharge``: a ``ChargeArbitrator``:

    - ``check(where, problems)``: record a missing setting
    - ``decide(measured, room, now)``: the charge actions for the surplus and the low tariff

Settings:

  - ``surplus_input``: the surplus calculator, an extra input (required).
  - ``tariff_input``: the tariff calculator, an extra input (required).
  - ``mode_entity``: the named entity that holds the balance mode (required).
  - ``policy_entity``: the named entity that holds the charge policy (required).
    ``solar_first`` serves the solar surplus before the grid;
    any other policy prefers the grid during the low tariff.

Behavior:

  - The charge wanted is the solar surplus plus, only in the mode ``night_tariff_boost`` during the low tariff,
    as much grid power as fits under the guard.
  - The reasons are:

    - ``charge_solar``
    - ``charge_tariff``
    - ``stop_charge`` (batteries charge but nothing is wanted)
  - Without any of them the earlier result stays.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from math import inf
from typing import Any, ClassVar

# OWN MODULES
from ..charge_arbitrator import ChargeArbitrator


# =============================================================================
# GRID CHARGE ARBITRATOR CLASS
# =============================================================================
class GridCharge(ChargeArbitrator):
  """Charge the batteries from the solar surplus or in the low tariff.

  Attributes:
    EXTRA_NAMES: Additional input and setting names.
    NOT_INPUT: Named settings that are not inputs.
    _SETTINGS: Setting keys the rule accepts.

  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  EXTRA_NAMES: ClassVar[tuple[str, ...]] = ("surplus", "tariff", "mode", "policy")
  NOT_INPUT: ClassVar[tuple[str, ...]] = ("grid_device", "mode", "policy")
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({
    "charge_min", "min_remaining_s", "grid_device", *ChargeArbitrator.setting_keys(("previous", "measurements", "limit", "peak", *EXTRA_NAMES)),
  })

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def check(self, where: str, problems: list[str]) -> None:
    """Record a missing setting.

    Args:
      where: Configuration path used in error messages.
      problems: List to which validation problems are appended.
    """
    for key in ("mode", "policy"):
      if self.names[key] not in self._model.settings:
        problems.append(f"{where}.settings.{self.setting_key(key)}: {self.names[key]} is not in the settings")

  def decide(self, measured: dict[str, Any], room: float, now: int) -> tuple[list[dict[str, Any]], str | None]:
    """Return the charge actions for the surplus and the low tariff.

    Args:
      measured: The ``measurements`` result.
      room: The grid power in kW that may be added under the guard.
      now: Current timestamp in seconds.

    Returns:
      Charge actions and their reason, or no actions and no reason.
    """
    surplus, tariff = self._read_input(self.names["surplus"]), self._read_input(self.names["tariff"])
    if surplus is None or tariff is None:
      return [], None
    solar = max(0.0, surplus["surplus"])
    boost = measured["settings"].get(self.names["mode"]) == "night_tariff_boost" and tariff["low"]
    grid = inf if boost else 0.0
    if solar > 0 and grid > 0 and measured["settings"].get(self.names["policy"]) == "solar_first":
      request, source = solar, "solar"
    elif grid > 0:
      request, source = grid, "tariff"
    else:
      request, source = solar, "solar"
    wanted = solar + min(max(0.0, request - solar), room)
    if wanted < self.numbers["charge_min"]:
      wanted = 0.0
    actions = self.charge(measured["values"], wanted, stop=True)
    if not actions:
      return [], None
    if all(action["verb"] == "idle" for action in actions):
      return actions, "stop_charge"
    return actions, f"charge_{source}"
