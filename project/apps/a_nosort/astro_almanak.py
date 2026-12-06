"""Astronomical almanac application.

Uses the almanac project module (``project/modules/almanak``) to calculate the Sun, Moon, planets, daily solar events, lunar rise, set and
culmination, and corrected lunar phase forecasts for the project location. A timer publishes the current payload; the datetime command
recalculates the same payload for a selected date. Home Assistant receives one state entity with structured attributes.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

# OWN MODULES
import almanak
from core import App, AppConfig, TrigEvery, TrigState
from core.time_util import LocalTime, dt_to_timestr
from integrations.hass.steps import set_sensor_attr
from modules.steps import steps_base
from modules.steps.steps_base import PipelineState

# =============================================================================
# GLOBALS
# =============================================================================
COMMAND_FORMAT = "%Y-%m-%d %H:%M:%S"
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


# =============================================================================
# APP CLASS
# =============================================================================
class AppAstroAlmanak(App):
  """Publish the astronomical almanac on one Home Assistant sensor."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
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
    state["local_time"] = self.ctx.store.local_time
    state["input_time"] = self.ctx.store.local_time.timestr_to_dt("2000-01-01 00:00:00", COMMAND_FORMAT)
    settings = self.ctx.config.settings
    self.add_handle("timer", TrigEvery(settings["offset"], settings["interval"]), AppAstroAlmanak.on_astro_timer)
    self.add_handle("command", TrigState(self.ctx.config.commands["command_entity"]), AppAstroAlmanak.on_astro_command)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_astro_timer(self, data: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Calculate and publish the almanac for now on every timer tick.

    Args:
      data (dict[str, Any]): Timer data, not used.
    """
    self._astro_calculate("timer")

  def on_astro_command(self, data: dict[str, Any]) -> None:
    """Store the date of the command (``yyyy-mm-dd HH:MM:SS``), then calculate and publish the almanac for it; other values are ignored.

    Args:
      data (dict[str, Any]): State change of the command entity; ``data["new"]`` holds the date text.
    """
    command = data.get("new")
    if not isinstance(command, str):
      return
    try:
      value = self.ctx.store.local_time.timestr_to_dt(command, COMMAND_FORMAT)
    except ValueError:
      self.logger.warning("AstroAlmanak command is not a datetime: %s", command)
      return
    self.ctx.state["input_time"] = value
    self._astro_calculate("command")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _astro_time(self) -> Any:
    """Return the calculation time: now, or the date from the command once one was given.

    Returns:
      Any: ``AstroTime`` in the project time zone.
    """
    local_time: LocalTime = self.ctx.state["local_time"]
    value = self.ctx.state["input_time"]
    cutoff = local_time.timestr_to_dt("2000-01-02 00:00:00", COMMAND_FORMAT)
    return almanak.AstroTime.create(None if value < cutoff else value, local_time.zone)

  def _astro_calculate(self, trig: str) -> None:
    """Calculate the almanac for the calculation time and publish it with the details as attributes.

    Args:
      trig (str): Name of the run, used in log lines (``timer`` or ``command``).
    """
    time = self._astro_time()
    observer = self.ctx.state["observer"]
    sun_times, moon_times = AppAstroAlmanak._astro_events(observer, time)
    moon_events = (("rise", moon_times.rise), ("set", moon_times.set), ("culm", moon_times.culm))
    attrs = {
      "pos": AppAstroAlmanak._astro_positions(observer, time),
      "sun_t": [{"event": name, "time": None if value is None else dt_to_timestr(value.d)} for name, value in sun_times.items()],
      "moon_t": [{"event": name, "time": None if value is None else dt_to_timestr(value.d)} for name, value in moon_events],
      "moon_p": AppAstroAlmanak._astro_phases(time),
    }
    state = PipelineState.init_pipeline(self, {"state": dt_to_timestr(time.d), "attr": attrs}, trigger=trig)
    with steps_base.section(state, log=True):
      set_sensor_attr(state, entity_id=self.ctx.config.settings["entity"])

  @staticmethod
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

  @staticmethod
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

  @staticmethod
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
        found = almanak.moon_one_phase(reference, target)
        items.append({"phase": f"{name}{cycle}", "time": None if found is None else dt_to_timestr(found.d)})
    return {"age": phase.age, "phase": phase.phase, "list": items}
