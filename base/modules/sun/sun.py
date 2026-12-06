"""Sunrise and sunset calculation and the ``TrigSun`` trigger."""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core import ProjectStore, TrigTask, cancellable_sleep, iscancelled
from core.triggers import Callback

# =============================================================================
# GLOBALS
# =============================================================================
EVENTS = ("sunrise", "sunset")
ZENITH = 90.833


# =============================================================================
# TRIGGER
# =============================================================================
@dataclass(frozen=True)
class TrigSun(TrigTask):
  """Run a callback every day at sunrise or sunset, shifted by an offset.

  Attributes:
    event (str): ``sunrise`` or ``sunset``.
    offset (float): Shift in minutes; negative runs earlier.
  """

  event: str
  offset: float = 0.0

  def __post_init__(self) -> None:
    """Validate the event name.

    Raises:
      ValueError: The event is not ``sunrise`` or ``sunset``.
    """
    if self.event not in EVENTS:
      raise ValueError("TrigSun event must be 'sunrise' or 'sunset'")


def next_fire(trigger: TrigSun, store: ProjectStore, after: dt.datetime) -> dt.datetime:
  """Return the next sunrise or sunset, shifted by the trigger offset, after a moment.

  Args:
    trigger (TrigSun): Trigger with the event and offset.
    store (ProjectStore): Project configuration with ``[location]`` latitude and longitude.
    after (dt.datetime): Aware moment; the result is later than this.

  Returns:
    dt.datetime: Aware UTC time of the next event.

  Raises:
    KeyError: The location is not configured.
    ValueError: No event follows within 3 days, as in polar day or night.
  """
  location = store.config["location"]
  after_utc = after.astimezone(dt.UTC)
  shift = dt.timedelta(minutes=trigger.offset)
  for days in range(3):
    moment = sun_time(after_utc.date() + dt.timedelta(days=days), float(location["latitude"]), float(location["longitude"]), trigger.event)
    if moment is not None and moment + shift > after_utc:
      return moment + shift
  raise ValueError(f"No {trigger.event} within the next 3 days")


def sun_task(trigger: TrigSun, callback: Callback) -> Callable[[Any, dict[str, Any]], Any]:
  """Create the task callback that runs ``callback`` at every sunrise or sunset.

  Register it with ``app.add_handle(key, trigger, sun_task(trigger, callback))``. The task ends when the trigger is cancelled.

  Args:
    trigger (TrigSun): Trigger with the event and offset.
    callback (Callback): Callback ``callback(app, data)`` scheduled at every event.

  Returns:
    Callable[[Any, dict[str, Any]], Any]: Asynchronous task callback for ``TrigTask`` registration.
  """

  async def run(app: Any, data: dict[str, Any]) -> None:
    """Wait for each event and schedule the callback until cancelled.

    Args:
      app (Any): Application that owns the trigger.
      data (dict[str, Any]): Task payload with the cancellation event.
    """
    while not iscancelled(data) and app.ctx.active:
      moment = next_fire(trigger, app.ctx.store, dt.datetime.now(dt.UTC))
      if not await cancellable_sleep(data, (moment - dt.datetime.now(dt.UTC)).total_seconds()):
        return
      if app.ctx.active:
        app.ctx.engine._schedule_callback(app.ctx.name, callback, {})
      # a moment past the event, so the next search skips it
      await cancellable_sleep(data, 1.0)

  return run


# =============================================================================
# SUN POSITION
# =============================================================================
def sun_time(date: dt.date, latitude: float, longitude: float, event: str) -> dt.datetime | None:
  """Calculate the UTC time of sunrise or sunset on a date.

  Args:
    date (dt.date): Day to calculate.
    latitude (float): Latitude in degrees, north positive.
    longitude (float): Longitude in degrees, east positive.
    event (str): ``sunrise`` or ``sunset``.

  Returns:
    dt.datetime | None: Aware UTC time, or None when the sun does not rise or set that day (polar day or night).

  Raises:
    ValueError: The event is not ``sunrise`` or ``sunset``.
  """
  if event not in EVENTS:
    raise ValueError("event must be 'sunrise' or 'sunset'")
  rising = event == "sunrise"
  lng_hour = longitude / 15
  t = date.timetuple().tm_yday + ((6 if rising else 18) - lng_hour) / 24
  anomaly = 0.9856 * t - 3.289
  sun_lng = (anomaly + 1.916 * _sind(anomaly) + 0.020 * _sind(2 * anomaly) + 282.634) % 360
  ra = math.degrees(math.atan(0.91764 * math.tan(math.radians(sun_lng)))) % 360
  ra += math.floor(sun_lng / 90) * 90 - math.floor(ra / 90) * 90
  sin_dec = 0.39782 * _sind(sun_lng)
  cos_dec = math.cos(math.asin(sin_dec))
  cos_h = (math.cos(math.radians(ZENITH)) - sin_dec * _sind(latitude)) / (cos_dec * math.cos(math.radians(latitude)))
  if abs(cos_h) > 1:
    return None
  hour_angle = (360 - math.degrees(math.acos(cos_h)) if rising else math.degrees(math.acos(cos_h))) / 15
  utc_hours = (hour_angle + ra / 15 - 0.06571 * t - 6.622 - lng_hour) % 24
  midnight = dt.datetime(date.year, date.month, date.day, tzinfo=dt.UTC)
  return midnight + dt.timedelta(milliseconds=round(utc_hours * 3_600_000))


def _sind(degrees: float) -> float:
  """Return the sine of an angle in degrees.

  Args:
    degrees (float): Angle in degrees.

  Returns:
    float: Sine of the angle.
  """
  return math.sin(math.radians(degrees))
