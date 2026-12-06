"""Astronomical almanac application.

Uses the almanac project module (``project/modules/almanak``) to calculate the Sun, Moon, planets, daily solar events, lunar rise, set and
culmination, and corrected lunar phase forecasts for the project location. A timer publishes the current payload; the datetime command
recalculates the same payload for a selected date. Home Assistant receives one state entity with structured attributes.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import almanak
from core import App, AppConfig, TrigEvery, TrigState
from integrations.hass.steps import set_sensor_attr
from modules.steps import steps_base
from modules.steps.steps_base import PipelineState

# =============================================================================
# GLOBALS
# =============================================================================
COMMAND_FORMAT = "%Y-%m-%d %H:%M:%S"
NO_DATE = datetime(2000, 1, 1)
PLANETS = (
  ("Mercurius", "mercury"),
  ("Venus", "venus"),
  ("Mars", "mars"),
  ("Jupiter", "jupiter"),
  ("Saturnus", "saturn"),
  ("Uranus", "uranus"),
  ("Neptunus", "neptunus"),
  ("Pluto", "pluto"),
)
PHASE_NAMES = ("new_moon", "first_quarter", "full_moon", "last_quarter")
PHASE_TARGETS = (0, 2, 4, 6)


def _zoned_text(value: datetime) -> str:
  """Format an aware datetime like Julia does: milliseconds without trailing zeros, and the UTC offset.

  Args:
    value (datetime): Aware datetime.

  Returns:
    str: Text such as ``2025-06-21T22:04:29.299+02:00``.
  """
  millis = value.microsecond // 1000
  fraction = f".{millis:03d}".rstrip("0") if millis else ""
  offset = value.strftime("%z")
  return f"{value.strftime('%Y-%m-%dT%H:%M:%S')}{fraction}{offset[:3]}:{offset[3:]}"


# =============================================================================
# APP
# =============================================================================
class AppAstroAlmanak(App):
  """Publish the astronomical almanac on one Home Assistant sensor."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging, command and sensor settings.

    ``commands.command_entity`` selects a date; ``settings.entity`` receives the result; ``interval`` and ``offset`` are the timer in seconds.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/astro_almanak.log",
      log_level="INFO",
      commands={"command_entity": "input_datetime.astro_almanak_cmd"},
      settings={"entity": "sensor.astro_almanak", "interval": 60, "offset": 5},
    )

  def initialize(self) -> None:
    """Build the observer and the time zone from the project ``[location]`` and register the timer and the command handler.

    Raises:
      KeyError: The project configuration has no ``[location]`` or a key is missing.
    """
    location = self.ctx.store.config["location"]
    state = self.ctx.state
    state["observer"] = almanak.AstroObserver.create(float(location["latitude"]), float(location["longitude"]), float(location["elevation"]))
    state["zone"] = ZoneInfo(str(location["time_zone"]))
    state["input_time"] = NO_DATE
    settings = self.ctx.config.settings
    self.add_handle("timer", TrigEvery(settings["offset"], settings["interval"]), on_astro_timer)
    self.add_handle("command", TrigState(self.ctx.config.commands["command_entity"]), on_astro_command)


# =============================================================================
# CALCULATION
# =============================================================================
def _astro_time(app: AppAstroAlmanak) -> Any:
  """Return the calculation time: now, or the date from the command once one was given.

  Args:
    app (AppAstroAlmanak): The application.

  Returns:
    Any: ``AstroTime`` in the project time zone.
  """
  zone = app.ctx.state["zone"]
  value = app.ctx.state["input_time"]
  return almanak.AstroTime.create(None if value < datetime(2000, 1, 2) else value, zone)


def _astro_time_value(value: Any) -> str | None:
  """Return the time of an almanac event as text.

  Args:
    value (Any): ``AstroTime`` or None.

  Returns:
    str | None: Text, or None when the event does not occur.
  """
  return None if value is None else _zoned_text(value.d)


def _astro_events(observer: Any, time: Any) -> tuple[dict[str, Any], Any]:
  """Return the solar events and the lunar events of the day.

  Args:
    observer (Any): Observer at the project location.
    time (Any): Calculation time.

  Returns:
    tuple[dict[str, Any], Any]: Sun event times by name, and the moon rise, set and culmination.
  """
  rad = math.radians
  definitions = {
    "night_end": (rad(108), False),
    "dawn": (rad(96), False),
    "sunrise_start": (rad(90 + 50 / 60), False),
    "sunrise_end": (rad(90.267), False),
    "noon": (0.0, False),
    "sunset_start": (rad(90.267), True),
    "sunset_end": (rad(90 + 50 / 60), True),
    "dusk": (rad(96), True),
    "night_start": (rad(108), True),
  }
  return almanak.sun_transit_times(observer, time, definitions), almanak.moon_rise_set_culm(observer, time)


def _astro_positions(observer: Any, time: Any) -> list[dict[str, Any]]:
  """Calculate the positions of the Sun, Moon and planets in degrees.

  Args:
    observer (Any): Observer at the project location.
    time (Any): Calculation time.

  Returns:
    list[dict[str, Any]]: Name, altitude, azimuth, distance to the Sun and distance to the Earth (AU; kilometers for the Moon) per body.
  """
  deg = math.degrees
  earth = almanak.celestial_data("earth", time)
  sun = almanak.calc_sun_all(observer, time, almanak.sun_celestial_data(earth), earth)
  moon = almanak.calc_moon_all(observer, time)
  positions = [
    {"name": "Zon", "altitude": deg(sun.horizontal.altitude), "azimuth": deg(sun.horizontal.azimuth), "sun_dist": "", "earth_dist": sun.distance},
    {"name": "Maan", "altitude": deg(moon.horizontal.altitude), "azimuth": deg(moon.horizontal.azimuth), "sun_dist": "", "earth_dist": moon.distance},
  ]
  for name, planet in PLANETS:
    result = almanak.calc_planet_all(observer, time, almanak.celestial_data(planet, time), earth)
    positions.append(
      {
        "name": name,
        "altitude": deg(result.horizontal.altitude),
        "azimuth": deg(result.horizontal.azimuth),
        "sun_dist": result.distance,
        "earth_dist": result.distance,
      }
    )
  return positions


def _astro_phases(time: Any) -> dict[str, Any]:
  """Calculate the lunar age, phase and the phase times of the previous and the current cycle.

  Args:
    time (Any): Calculation time.

  Returns:
    dict[str, Any]: ``age``, ``phase`` and ``list`` of phase names with their time; the name ends with ``0`` for the previous cycle and ``1``.
  """
  phase = almanak.moon_phases(time)
  time0 = almanak.AstroTime.create(time.d - timedelta(days=27), time.tz)
  items = []
  for cycle, reference in enumerate((time0, time)):
    for name, target in zip(PHASE_NAMES, PHASE_TARGETS, strict=True):
      items.append({"phase": f"{name}{cycle}", "time": _astro_time_value(almanak.moon_one_phase(reference, target))})
  return {"age": phase.age, "phase": phase.phase, "list": items}


def _astro_calculate(app: AppAstroAlmanak, trig: str) -> None:
  """Calculate the almanac for the calculation time and publish it with the details as attributes.

  Args:
    app (AppAstroAlmanak): The application.
    trig (str): Name of the run, used in log lines (``timer`` or ``command``).
  """
  time = _astro_time(app)
  observer = app.ctx.state["observer"]
  sun_times, moon_times = _astro_events(observer, time)
  attrs = {
    "pos": _astro_positions(observer, time),
    "sun_t": [{"event": name, "time": _astro_time_value(value)} for name, value in sun_times.items()],
    "moon_t": [{"event": name, "time": _astro_time_value(getattr(moon_times, name))} for name in ("rise", "set", "culm")],
    "moon_p": _astro_phases(time),
  }
  state = PipelineState.from_data({"state": _zoned_text(time.d), "attr": attrs}, trigger=trig, context=app.ctx.state)
  state.logger = app.ctx.logger
  with steps_base.section(state, log=True):
    set_sensor_attr(state, entity_id=app.ctx.config.settings["entity"])


def on_astro_timer(app: AppAstroAlmanak, data: dict[str, Any]) -> None:
  """Calculate and publish the almanac for now on every timer tick.

  Args:
    app (AppAstroAlmanak): The application.
    data (dict[str, Any]): Timer data, not used.
  """
  _astro_calculate(app, "timer")


def on_astro_command(app: AppAstroAlmanak, data: dict[str, Any]) -> None:
  """Store the date of the command (``yyyy-mm-dd HH:MM:SS``), then calculate and publish the almanac for it; other values are ignored.

  Args:
    app (AppAstroAlmanak): The application.
    data (dict[str, Any]): State change of the command entity; ``data["new"]`` holds the date text.
  """
  command = data.get("new")
  if not isinstance(command, str):
    return
  try:
    value = datetime.strptime(command, COMMAND_FORMAT)
  except ValueError:
    app.logger.warning("AstroAlmanak command is not a datetime: %s", command)
    return
  app.ctx.state["input_time"] = value
  _astro_calculate(app, "command")
