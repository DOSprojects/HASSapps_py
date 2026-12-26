"""Registry: the rule classes of the energy controller, per section and name.

Public API:

  - ``REGISTRY``: the rule classes per section (``calculators``, ``arbitrators``, ``actors``) and name.
  - ``COMMANDING``: the names of the actors that command devices.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

# OWN MODULES
from .actors.cost_hass.cost_hass import CostHass
from .actors.device_commands.device_commands import DeviceCommands
from .actors.quarterpeak_hass.quarterpeak_hass import QuarterpeakHass
from .arbitrators.grid_charge.grid_charge import GridCharge
from .arbitrators.peak_guard.peak_guard import PeakGuard
from .arbitrators.plan_charge.plan_charge import PlanCharge
from .arbitrators.quarterpeak_log.quarterpeak_log import QuarterpeakLog
from .arbitrators.surplus_loads.surplus_loads import SurplusLoads
from .calculators.battery_plan.battery_plan import BatteryPlan
from .calculators.cost.cost import Cost
from .calculators.home_profile.home_profile import HomeProfile
from .calculators.measurements.measurements import Measurements
from .calculators.quarterpeak_limit.quarterpeak_limit import QuarterpeakLimit
from .calculators.quarterpeak_predict.quarterpeak_predict import QuarterpeakPredict
from .calculators.solar_forecast.solar_forecast import SolarForecastRule
from .calculators.solar_surplus.solar_surplus import SolarSurplus
from .calculators.tariff.tariff import Tariff
from .rule import Rule

REGISTRY: dict[str, dict[str, type[Rule]]] = {
  "calculators": {
    "battery_plan": BatteryPlan,
    "cost": Cost,
    "home_profile": HomeProfile,
    "measurements": Measurements,
    "quarterpeak_limit": QuarterpeakLimit,
    "quarterpeak_predict": QuarterpeakPredict,
    "solar_forecast": SolarForecastRule,
    "solar_surplus": SolarSurplus,
    "tariff": Tariff,
  },
  "arbitrators": {
    "grid_charge": GridCharge, "peak_guard": PeakGuard, "plan_charge": PlanCharge,
    "quarterpeak_log": QuarterpeakLog, "surplus_loads": SurplusLoads,
  },
  "actors": {"cost_hass": CostHass, "device_commands": DeviceCommands, "quarterpeak_hass": QuarterpeakHass},
}
COMMANDING = frozenset(name for name, rule_class in REGISTRY["actors"].items() if rule_class.commands)
