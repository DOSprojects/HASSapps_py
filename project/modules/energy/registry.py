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
from .rule_1_calculators.aggregate.aggregate import Aggregate
from .rule_1_calculators.battery_plan.battery_plan import BatteryPlan
from .rule_1_calculators.bill.bill import Bill
from .rule_1_calculators.cost.cost import Cost
from .rule_1_calculators.current_tariff.current_tariff import CurrentTariff
from .rule_1_calculators.quarterpeak_limit.quarterpeak_limit import QuarterpeakLimit
from .rule_1_calculators.quarterpeak_predict.quarterpeak_predict import QuarterpeakPredict
from .rule_1_calculators.read_measurements.read_measurements import ReadMeasurements
from .rule_1_calculators.read_prices.read_prices import ReadPrices
from .rule_1_calculators.solar_forecast.solar_forecast import SolarForecastRule
from .rule_1_calculators.solar_surplus.solar_surplus import SolarSurplus
from .rule_1_calculators.week_profile.week_profile import WeekProfileRule
from .rule_2_arbitrators.grid_charge.grid_charge import GridCharge
from .rule_2_arbitrators.plan_charge.plan_charge import PlanCharge
from .rule_2_arbitrators.quarterpeak_guard.quarterpeak_guard import QuarterpeakGuard
from .rule_2_arbitrators.surplus_loads.surplus_loads import SurplusLoads
from .rule_3_actors.bill_hass.bill_hass import BillHass
from .rule_3_actors.cost_hass.cost_hass import CostHass
from .rule_3_actors.device_commands.device_commands import DeviceCommands
from .rule_3_actors.quarterpeak_hass.quarterpeak_hass import QuarterpeakHass
from .rule_3_actors.result_log.result_log import ResultLog

REGISTRY: dict[str, dict[str, type[Rule]]] = {
  "calculators": {
    "aggregate": Aggregate,
    "battery_plan": BatteryPlan,
    "bill": Bill,
    "cost": Cost,
    "current_tariff": CurrentTariff,
    "quarterpeak_limit": QuarterpeakLimit,
    "quarterpeak_predict": QuarterpeakPredict,
    "read_measurements": ReadMeasurements,
    "read_prices": ReadPrices,
    "solar_forecast": SolarForecastRule,
    "solar_surplus": SolarSurplus,
    "week_profile": WeekProfileRule,
  },
  "arbitrators": {
    "grid_charge": GridCharge, "plan_charge": PlanCharge, "quarterpeak_guard": QuarterpeakGuard, "surplus_loads": SurplusLoads,
  },
  "actors": {"bill_hass": BillHass, "cost_hass": CostHass, "device_commands": DeviceCommands, "quarterpeak_hass": QuarterpeakHass, "result_log": ResultLog},
}
COMMANDING = frozenset(name for name, rule_class in REGISTRY["actors"].items() if rule_class.commands)
