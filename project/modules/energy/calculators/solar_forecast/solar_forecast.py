"""Calculator ``solar_forecast``: the expected PV power from the cloud forecast of the weather app.

The weather app publishes the clouds in a named event (see the payload contract in ``solar.py``). The rule keeps the last valid payload and, on every
tick, gives the power expected now. An invalid payload is logged and the old forecast stays. The forecast counts as stale when it is older than
``max_age``.

It has no input. It needs at least one ``solar`` device with its panel settings and an inverter, and the project ``location``. Options: ``event``
(name of the event, default ``clouds_forecast``) and ``max_age`` (seconds, default 21600).

The result is ``{"expected": kW or None, "fresh": bool, "source": SolarForecast}``. ``expected`` is None while the forecast is stale or missing;
``source`` lets a rule that looks ahead ask for the power or energy of a later moment."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import Any

# OWN MODULES
from ...rule import Rule
from .solar import SolarForecast


# =============================================================================
# SOLAR FORECAST CALCULATOR CLASS
# =============================================================================
class SolarForecastRule(Rule):
  """Turn the cloud forecast into the expected PV power."""

  OPTIONS = frozenset({"event", "max_age"})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule and the forecaster of the solar devices.

    Raises:
      ValueError: An option, the topology or the project location is invalid."""
    super().__init__(*args, **kwargs)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    event, max_age = self.options.get("event", "clouds_forecast"), self.options.get("max_age", 6 * 3600)
    if not isinstance(event, str) or not event.strip():
      problems.append(f"{where}.options.event: must be an event name")
    if isinstance(max_age, bool) or not isinstance(max_age, (int, float)) or not math.isfinite(max_age) or max_age <= 0:
      problems.append(f"{where}.options.max_age: must be a number of seconds above 0")
    location = self.ctx.store.config.get("location") or {}
    if not all(isinstance(location.get(key), (int, float)) for key in ("latitude", "longitude")):
      problems.append(f"{where}: the project location needs a latitude and a longitude")
    if problems:
      raise ValueError("; ".join(problems))
    topology: dict[str, dict[str, Any]] = {}
    for device, info in self.model.devices.items():
      topology.setdefault(info["kind"], {})[device] = info["config"]
    try:
      forecast = SolarForecast.from_topology(topology, float(location["latitude"]), float(location["longitude"]), self.ctx.store.local_time.zone, int(max_age))
    except (ValueError, KeyError, TypeError) as error:
      raise ValueError(f"{where}: {error}") from error
    if forecast is None:
      raise ValueError(f"{where}: the topology has no solar device")
    self.forecast = forecast
    self.event = event.strip()

  def on_event(self, data: dict[str, Any]) -> None:
    """Take a cloud forecast; an invalid payload is logged and the old forecast stays."""
    try:
      self.forecast.update(data, self.ctx.store.local_time.timestamp_int())
    except ValueError as error:
      self.logger.warning("%s ignores the cloud forecast: %s", self.name, error)

  def on_tick(self, data: dict[str, Any]) -> None:
    """Store the power expected now."""
    now = int(data["at"])
    fresh = self.forecast.fresh(now)
    self.put({"expected": self.forecast.power_at(now) if fresh else None, "fresh": fresh, "source": self.forecast})
