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
from .rule import Rule
from .rule_1_calculators.battery_plan.battery_plan import BatteryPlan
from .rule_1_calculators.cost.cost import Cost
from .rule_1_calculators.home_profile.home_profile import HomeProfile
from .rule_1_calculators.measurements.measurements import Measurements
from .rule_1_calculators.quarterpeak_limit.quarterpeak_limit import QuarterpeakLimit
from .rule_1_calculators.quarterpeak_predict.quarterpeak_predict import QuarterpeakPredict
from .rule_1_calculators.solar_forecast.solar_forecast import SolarForecastRule
from .rule_1_calculators.solar_surplus.solar_surplus import SolarSurplus
from .rule_1_calculators.tariff.tariff import Tariff
from .rule_2_arbitrators.grid_charge.grid_charge import GridCharge
from .rule_2_arbitrators.peak_guard.peak_guard import PeakGuard
from .rule_2_arbitrators.plan_charge.plan_charge import PlanCharge
from .rule_2_arbitrators.surplus_loads.surplus_loads import SurplusLoads
from .rule_3_actors.cost_hass.cost_hass import CostHass
from .rule_3_actors.device_commands.device_commands import DeviceCommands
from .rule_3_actors.quarterpeak_hass.quarterpeak_hass import QuarterpeakHass
from .rule_3_actors.result_log.result_log import ResultLog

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
    "grid_charge": GridCharge, "peak_guard": PeakGuard, "plan_charge": PlanCharge, "surplus_loads": SurplusLoads,
  },
  "actors": {"cost_hass": CostHass, "device_commands": DeviceCommands, "quarterpeak_hass": QuarterpeakHass, "result_log": ResultLog},
}
COMMANDING = frozenset(name for name, rule_class in REGISTRY["actors"].items() if rule_class.commands)
