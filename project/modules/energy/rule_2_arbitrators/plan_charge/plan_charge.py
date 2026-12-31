"""Arbitrator ``plan_charge``: charge the batteries from the grid in a slot of the battery plan.

Extends the result of the earlier arbitrator; see ``charge_arbitrator.py`` for the shared inputs, settings and rules.

Public API:

  - ``PlanCharge``: a ``ChargeArbitrator``:

    - ``decide(measured, room, now)``: the charge actions of the planned slot

Settings:

  - ``plan_input``: the calculator that holds the plan target, an extra input (default ``battery_plan``).

Behavior:

  - It adds ``charge`` actions only in a planned charge slot, never a stop.
    The charge is limited by the room under the guard and the inverter caps.
  - The reason is ``charge_plan``.
    Without a plan, in an ``auto`` slot or without charge room the earlier result stays.
  - Put it after ``grid_charge``: in the night tariff boost mode that rule already charges.
  - The old energy module ran this rule observe-only; here it acts, there is no observe mode.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, ClassVar

# OWN MODULES
from ..charge_arbitrator import ChargeArbitrator


# =============================================================================
# PLAN CHARGE ARBITRATOR CLASS
# =============================================================================
class PlanCharge(ChargeArbitrator):
  """Charge the batteries when the plan says so.

  Attributes:
    EXTRA_NAMES: Additional input name for the plan.
    _SETTINGS: Setting keys the rule accepts.

  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  EXTRA_NAMES: ClassVar[tuple[str, ...]] = ("plan",)
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({
    "charge_min", "min_remaining_s", "grid_device", *ChargeArbitrator.setting_keys(("previous", "measurements", "limit", "peak", *EXTRA_NAMES)),
  })

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def decide(self, measured: dict[str, Any], room: float, now: int) -> tuple[list[dict[str, Any]], str | None]:
    """Return the charge actions of the planned slot.

    Args:
      measured: The ``measurements`` result.
      room: The grid power in kW that may be added under the guard.
      now: Current timestamp in seconds.

    Returns:
      Charge actions and their reason, or no actions and no reason.
    """
    planned = self._read_input(self.names["plan"])
    target = None if planned is None else planned["target"]
    if target is None or target["mode"] != "charge" or target["kw"] <= 0:
      return [], None
    actions = self.charge(measured["values"], min(target["kw"], room))
    return actions, "charge_plan" if actions else None
