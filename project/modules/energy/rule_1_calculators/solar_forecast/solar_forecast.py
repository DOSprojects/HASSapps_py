"""Calculator ``solar_forecast``: the expected PV power from the cloud forecast of the weather app.

Public API:

  - ``SolarForecastRule``: the ``Rule`` that keeps the forecast. Its result is:

    ::

      {
        "expected": kW or None,
        "current": bool,
        "today": {"start", "step", "kw"} or None,
        "tomorrow": {"start", "step", "kw"} or None,
        "source": SolarForecast,
      }

    - ``expected``: the PV power in kW that the panels give now under the forecast clouds.
      It is None while the forecast is stale or missing.
    - ``current``: True while a forecast exists and is not older than ``max_age``.
    - ``today`` and ``tomorrow``: the slots of the local day, from midnight to midnight: the ``start`` of the first slot,
      the ``step`` in seconds and the power in kW per slot (``kw``). They are None while the forecast is stale or missing,
      and ``kw`` is empty for a day that the forecast does not reach.
    - ``source``: the forecast itself,
      so a rule that looks ahead (``battery_plan``) can ask for the power or energy of a later moment.
    - The power already accounts for the inverter limit of each panel group.
  - ``on_event(data)``: accept a cloud forecast and retain the previous forecast when it is invalid.

Settings:

  - ``max_age``: seconds (default 21600).
  - ``clouds_entity``: ``mem`` tag that the weather app fills (required).
    The rule subscribes to it and, on its first tick, reads the last stored forecast,
    so it does not wait for the next update after a controller reload.
    The ``mem`` integration must run.

Events:

  - The ``mem`` state change of ``clouds_entity``, whose payload is the cloud forecast of the weather app
    (see the payload contract in ``cloud_forecast.py``).

Behavior:

  - It has no inputs.
    It needs at least one ``solar`` device with its panel settings and an inverter, and the project ``location``.
  - The rule keeps the last valid payload and, on every tick, gives the power expected now.
  - An invalid payload is logged and the old forecast stays.
  - The forecast counts as stale when it is older than ``max_age``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import re
from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from core.utils import is_number

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule
from .array_forecast import SolarPlant
from .cloud_forecast import SolarForecast


# =============================================================================
# SOLAR FORECAST CALCULATOR CLASS
# =============================================================================
class SolarForecastRule(Rule):
  """Turn the cloud forecast into the expected PV power.

  Attributes:
    _SETTINGS: Setting keys accepted by this calculator.
    forecast: PV forecast built from the configured solar topology.
    event: Name of the event carrying cloud forecast payloads.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"clouds_entity", "max_age"})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and the forecaster for the configured solar devices.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: a setting, the topology, or the project location is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    tag, max_age = self._required_name("clouds_entity"), self._settings.get("max_age", 6 * 3600)
    if not isinstance(tag, str) or not re.fullmatch(r"mem\.[a-z0-9_]+", tag):
      problems.append(f"{where}.settings.clouds_entity: must be a mem tag like mem.clouds_forecast")
    if not is_number(max_age, above=0):
      problems.append(f"{where}.settings.max_age: must be a number of seconds above 0")
    location = self.ctx.store.config.get("location") or {}
    if not all(isinstance(location.get(key), (int, float)) for key in ("latitude", "longitude")):
      problems.append(f"{where}: the project location needs a latitude and a longitude")
    if problems:
      raise ValueError("; ".join(problems))
    try:
      plant = SolarPlant.from_devices(
        {name: info["config"] for name, info in self._model.devices.items() if info["kind"] == "solar"},
        {name: info["config"] for name, info in self._model.devices.items() if info["kind"] == "inverter"},
        float(location["latitude"]),
        float(location["longitude"]),
        self.ctx.store.local_time.zone,
      )
    except (ValueError, KeyError, TypeError) as error:
      raise ValueError(f"{where}: {error}") from error
    self.forecast = SolarForecast(plant.clear_sky, plant.cloud_factor, int(max_age))
    self.entity = self.tag = tag
    self._seeded = False
    self._max_age = float(max_age)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Store the PV power expected at the current tick.

    Args:
      state: Pipeline state shared with the other rules.
    """
    now = int(self._at)
    if not self._seeded:
      self._seed()
    current = self.forecast.is_current(now)
    result: dict[str, Any] = {"expected": self.forecast.power_at(now) if current else None, "current": current, "today": None, "tomorrow": None, "source": self.forecast}
    if current:
      local_time = self.ctx.store.local_time
      midnight = local_time.timestamp_midnight(now)
      next_midnight, last_midnight = local_time.timestamp_add_days(midnight, 1), local_time.timestamp_add_days(midnight, 2)
      result["today"], result["tomorrow"] = self.forecast.slots(midnight, next_midnight), self.forecast.slots(next_midnight, last_midnight)
    self._store_result(result)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_event(self, data: dict[str, Any]) -> None:
    """Accept a cloud forecast and retain the previous forecast when it is invalid.

    Args:
      data: Event payload containing the forecast start, slot size, and cloud percentages.
    """
    try:
      self.forecast.update(data, self.ctx.store.local_time.now_timestamp_int())
    except ValueError as error:
      self._logger.warning("%s ignores the cloud forecast: %s", self.name, error)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _seed(self) -> None:
    """Load the last forecast from ``mem`` once, when the integration runs and holds a recent one."""
    self._seeded = True
    store = self.ctx.state.get("mem")
    payload = store.get_value(self.tag, max_age=self._max_age) if store is not None else None
    if payload is not None:
      self.on_event(payload)
