"""Solar module for photovoltaic power calculations.

Provides structures and functions for solar installations, panel specifications, obstructions and related calculations.

Example::

  spec = SolarSpec(50.8, 4.35, 35, 180, 0.4, 0.5, 2.0, 4, -0.004, 45, 25, 0.01, 10, ZoneInfo("Europe/Brussels"), [(0.0, 0.0, 1.0, 1.0, 0.0, 1.0)])
  calc_pv_power(spec, 1706702400.0, 25.0)

Angles supplied to :class:`SolarSpec` and obstruction tuples are in degrees. Timestamps are UTC Unix timestamps. Obstruction tuples contain
``(distance, azimuth, width, depth, orientation, height)``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import NamedTuple
from zoneinfo import ZoneInfo

SOLAR_CONSTANT = 1.361
DIFFUSE_FRACTION = 0.1
SHADE_FRACTION_THRESHOLD = 0.15  # Fraction of a panel area that must be covered before it is shaded.

Point = tuple[float, float]
Vector = tuple[float, float, float]


class Shadow(NamedTuple):
  """Shadow of one obstruction on the array: clipped polygon, area in square metres and fraction of the array."""

  polygon: list[Point]
  area: float
  fraction: float


@dataclass(frozen=True)
class Obstruction:
  """One fixed rectangular box relative to the centre of the PV array.

  Args:
    center_x (float): East coordinate of the centre in metres.
    center_y (float): North coordinate of the centre in metres.
    width (float): Footprint width in metres.
    depth (float): Footprint depth in metres.
    orientation (float): Bearing of the width axis in radians.
    height (float): Box height in metres above the roof plane.
  """

  center_x: float
  center_y: float
  width: float
  depth: float
  orientation: float
  height: float

  @classmethod
  def from_polar(cls, distance: float, azimuth: float, width: float, depth: float, orientation: float, height: float) -> Obstruction:
    """Create an obstruction from a polar position and angles in degrees.

    Args:
      distance (float): Distance of the centre from the array in metres.
      azimuth (float): Bearing of the centre in degrees clockwise from north.
      width (float): Footprint width in metres.
      depth (float): Footprint depth in metres.
      orientation (float): Bearing of the width axis in degrees.
      height (float): Box height in metres.

    Returns:
      Obstruction: Obstruction with east/north coordinates and a radian orientation.
    """
    azimuth_rad = math.radians(azimuth)
    return cls(distance * math.sin(azimuth_rad), distance * math.cos(azimuth_rad), float(width), float(depth), math.radians(orientation), float(height))


@dataclass(frozen=True, init=False)
class SolarSpec:
  """PV array specification; angles are given in degrees and stored in radians.

  Args:
    latitude (float): Latitude in degrees.
    longitude (float): Longitude in degrees.
    panel_tilt (float): Panel tilt in degrees.
    panel_azimuth (float): Panel azimuth in degrees clockwise from north.
    panel_power (float): Power per panel for 1 kW/m² irradiance.
    panel_width (float): Panel width in metres.
    panel_height (float): Panel height in metres.
    panels_n (int): Number of panels in one row.
    panel_temp_coefficient (float): Power temperature coefficient per degree.
    panel_noct (float): Nominal operating cell temperature.
    panel_temp_rated (float): Rated cell temperature.
    panel_roof_effect_coeff (float): Roof heating coefficient.
    inverter_power (float): Inverter limit in kW.
    timezone (tzinfo): Installation time zone.
    obstructions (Iterable): Obstructions or six-value tuples.

  Raises:
    ValueError: ``panels_n`` is not positive.
  """

  latitude: float
  longitude: float
  panel_tilt: float
  panel_azimuth: float
  panel_power: float
  panel_width: float
  panel_height: float
  panels_n: int
  panel_temp_coefficient: float
  panel_noct: float
  panel_temp_rated: float
  panel_roof_effect_coeff: float
  inverter_power: float
  timezone: tzinfo
  obstructions: tuple[Obstruction, ...]

  def __init__(
    self,
    latitude: float,
    longitude: float,
    panel_tilt: float,
    panel_azimuth: float,
    panel_power: float,
    panel_width: float,
    panel_height: float,
    panels_n: int,
    panel_temp_coefficient: float,
    panel_noct: float,
    panel_temp_rated: float,
    panel_roof_effect_coeff: float,
    inverter_power: float,
    timezone: tzinfo,
    obstructions: Iterable[Obstruction | Sequence[float]],
  ) -> None:
    if panels_n <= 0:
      raise ValueError("panels_n must be positive")
    items = tuple(o if isinstance(o, Obstruction) else Obstruction.from_polar(*o) for o in obstructions)
    values = {
      "latitude": math.radians(latitude),
      "longitude": float(longitude),
      "panel_tilt": math.radians(panel_tilt),
      "panel_azimuth": math.radians(panel_azimuth),
      "panel_power": float(panel_power),
      "panel_width": float(panel_width),
      "panel_height": float(panel_height),
      "panels_n": int(panels_n),
      "panel_temp_coefficient": float(panel_temp_coefficient),
      "panel_noct": float(panel_noct),
      "panel_temp_rated": float(panel_temp_rated),
      "panel_roof_effect_coeff": float(panel_roof_effect_coeff),
      "inverter_power": float(inverter_power),
      "timezone": timezone,
      "obstructions": items,
    }
    for name, value in values.items():
      object.__setattr__(self, name, value)


def _inverter_power(power: float, inverter_power: float) -> float:
  return max(0.0, min(power, inverter_power))


def _day_instants(tstamp: float, zone: tzinfo) -> list[datetime]:
  local = datetime.fromtimestamp(tstamp, UTC).astimezone(zone)
  start = datetime.combine(local.date(), datetime.min.time(), tzinfo=zone).astimezone(UTC)
  return [start + timedelta(hours=hour) for hour in range(24)]


def calc_ometeo_clouds(tstamp: float, times: Sequence[str], clouds: Sequence[int], tz: str = "Europe/Brussels") -> tuple[float, list[int]]:
  """Extract the 24 local-hour cloud forecast for the date containing ``tstamp``.

  Args:
    tstamp (float): UTC Unix timestamp.
    times (Sequence[str]): Open-Meteo local-time labels in ``yyyy-mm-ddTHH:MM`` format.
    clouds (Sequence[int]): Cloud percentages corresponding to ``times``.
    tz (str): IANA time zone name used by the labels.

  Returns:
    tuple[float, list[int]]: Mean cloud and 24 hourly clouds; missing hours default to 100 percent.
  """
  zone = ZoneInfo(tz)
  index_of = {label: index for index, label in reversed(list(enumerate(times)))}
  daily = [100] * 24
  mean = 0
  for hour, instant in enumerate(_day_instants(tstamp, zone)):
    index = index_of.get(instant.astimezone(zone).strftime("%Y-%m-%dT%H:%M"))
    if index is not None:
      daily[hour] = clouds[index]
      mean += clouds[index]
  return mean / 24, daily


def _solar_position(array: SolarSpec, tstamp: float) -> tuple[float, float]:
  moment = datetime.fromtimestamp(tstamp, UTC)
  day_of_year = moment.timetuple().tm_yday
  latitude = array.latitude
  local_hour = moment.hour + moment.minute / 60 + moment.second / 3600
  b = math.radians((day_of_year - 81.0) * 360.0 / 365.0)
  equation_of_time = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
  solar_time = local_hour + (4 * array.longitude + equation_of_time) / 60
  hour_angle = math.radians(15 * (solar_time - 12.0))
  declination = math.radians(23.45) * math.sin(2 * math.pi / 365 * (day_of_year - 81))
  sin_elevation = max(-1.0, min(1.0, math.sin(latitude) * math.sin(declination) + math.cos(latitude) * math.cos(declination) * math.cos(hour_angle)))
  azimuth = (math.atan2(math.sin(hour_angle), math.cos(hour_angle) * math.sin(latitude) - math.tan(declination) * math.cos(latitude)) + math.pi) % (2 * math.pi)
  return math.degrees(math.asin(sin_elevation)), math.degrees(azimuth)


def calc_pv_power(array: SolarSpec, tstamp: float, temp: float) -> float:
  """Calculate the instantaneous PV output in kW.

  Args:
    array (SolarSpec): Installation.
    tstamp (float): UTC Unix timestamp.
    temp (float): Ambient temperature in degrees Celsius.

  Returns:
    float: Output in kW, zero when the sun is below the usable horizon or the panel faces away from the sun.
  """
  sun_elevation, sun_azimuth = _solar_position(array, tstamp)
  if sun_elevation <= 0:
    return 0.0
  zenith = math.radians(90 - sun_elevation)
  cos_incidence = math.cos(zenith) * math.cos(array.panel_tilt) + math.sin(zenith) * math.sin(array.panel_tilt) * math.cos(math.radians(sun_azimuth) - array.panel_azimuth)
  if cos_incidence <= 0 or zenith >= math.radians(96.07995):
    return 0.0
  air_mass = 1 / (math.cos(zenith) + 0.50572 * (96.07995 - math.degrees(zenith)) ** -1.6364)
  extraterrestrial = SOLAR_CONSTANT * 0.7 ** (air_mass**0.678)
  direct = extraterrestrial * cos_incidence
  if not math.isfinite(direct) or direct <= 0:
    return 0.0
  irradiance = direct + extraterrestrial * DIFFUSE_FRACTION
  correction = array.panel_temp_coefficient * (temp + ((array.panel_noct - 20) / 800) * irradiance + array.panel_roof_effect_coeff * irradiance - array.panel_temp_rated)
  return irradiance * array.panel_power * (1 + correction)


def calc_day_power(array: SolarSpec, tstamp: float) -> tuple[float, list[float]]:
  """Calculate the cloud-free hourly PV output for the local calendar day.

  Args:
    array (SolarSpec): Installation.
    tstamp (float): UTC Unix timestamp that selects the local date.

  Returns:
    tuple[float, list[float]]: Total and 24 inverter-limited hourly kW values.
  """
  powers = [_inverter_power(calc_pv_power(array, i.timestamp(), array.panel_temp_rated), array.inverter_power) for i in _day_instants(tstamp, array.timezone)]
  return sum(powers), powers


def calc_real_power(clouds: Sequence[float], max_power: Sequence[float]) -> tuple[float, list[float]]:
  """Apply the cloud attenuation model to hourly maximum power.

  Args:
    clouds (Sequence[float]): Cloud percentages 0..100.
    max_power (Sequence[float]): Cloud-free hourly power in kW.

  Returns:
    tuple[float, list[float]]: Total and attenuated hourly power.

  Raises:
    ValueError: The lengths differ.
  """
  if len(clouds) != len(max_power):
    raise ValueError("clouds and max_power must have equal lengths")
  powers = [(1 - 0.75 * (cloud / 100) ** 3) * power for cloud, power in zip(clouds, max_power, strict=True)]
  return sum(powers), powers


def calc_real_power_shadow(clouds: Sequence[float], max_power: Sequence[float], shadows: Sequence[Sequence[bool]]) -> tuple[float, list[float]]:
  """Apply cloud attenuation and panel shading to hourly maximum power.

  Args:
    clouds (Sequence[float]): Cloud percentages 0..100.
    max_power (Sequence[float]): Cloud-free hourly power in kW.
    shadows (Sequence[Sequence[bool]]): One panel-shading flag list per hour.

  Returns:
    tuple[float, list[float]]: Total and adjusted hourly power.

  Raises:
    ValueError: The lengths differ or an hourly shadow list is empty.
  """
  if len(clouds) != len(max_power) or len(shadows) != len(max_power):
    raise ValueError("clouds, shadows and max_power must have equal lengths")
  powers = []
  for cloud, power, panels in zip(clouds, max_power, shadows, strict=True):
    if not panels:
      raise ValueError("each hourly shadow vector must contain at least one panel")
    unshaded = (len(panels) - sum(1 for flag in panels if flag)) / len(panels)
    powers.append((1 - 0.75 * (cloud / 100) ** 3) * power * unshaded)
  return sum(powers), powers


# -----------------------------------------------------------------------------
# SHADOWS
# -----------------------------------------------------------------------------
def _dot(a: Vector, b: Vector) -> float:
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _roof_basis(inclination: float, azimuth: float) -> tuple[Vector, Vector, Vector]:
  normal = (math.sin(inclination) * math.sin(azimuth), math.sin(inclination) * math.cos(azimuth), math.cos(inclination))
  width_axis = (math.cos(azimuth), -math.sin(azimuth), 0.0)
  height_axis = (math.cos(inclination) * math.sin(azimuth), math.cos(inclination) * math.cos(azimuth), -math.sin(inclination))
  return normal, width_axis, height_axis


def _clip_half_plane(polygon: list[Point], axis: int, bound: float, keep_greater: bool) -> list[Point]:
  if not polygon:
    return []
  result: list[Point] = []
  previous = polygon[-1]
  previous_inside = previous[axis] >= bound if keep_greater else previous[axis] <= bound
  for current in polygon:
    current_inside = current[axis] >= bound if keep_greater else current[axis] <= bound
    if current_inside != previous_inside:
      fraction = (bound - previous[axis]) / (current[axis] - previous[axis])
      result.append((previous[0] + fraction * (current[0] - previous[0]), previous[1] + fraction * (current[1] - previous[1])))
    if current_inside:
      result.append(current)
    previous, previous_inside = current, current_inside
  return result


def _clip_to_bounds(polygon: list[Point], x_min: float, x_max: float, y_min: float, y_max: float) -> list[Point]:
  clipped = _clip_half_plane(polygon, 0, x_min, True)
  clipped = _clip_half_plane(clipped, 0, x_max, False)
  clipped = _clip_half_plane(clipped, 1, y_min, True)
  return _clip_half_plane(clipped, 1, y_max, False)


def _polygon_area(polygon: list[Point]) -> float:
  if len(polygon) < 3:
    return 0.0
  area = 0.0
  for index, (x, y) in enumerate(polygon):
    next_x, next_y = polygon[(index + 1) % len(polygon)]
    area += x * next_y - next_x * y
  return abs(area) / 2


def _project_obstruction_shadow(array: SolarSpec, obstruction: Obstruction, sun_elevation: float, sun_azimuth: float) -> Shadow:
  if sun_elevation <= 0:
    return Shadow([], 0.0, 0.0)
  inclination, roof_azimuth = array.panel_tilt, array.panel_azimuth
  normal, width_axis, height_axis = _roof_basis(inclination, roof_azimuth)
  elevation, azimuth = math.radians(sun_elevation), math.radians(sun_azimuth)
  ray = (-math.cos(elevation) * math.sin(azimuth), -math.cos(elevation) * math.cos(azimuth), -math.sin(elevation))
  denominator = _dot(normal, ray)
  if abs(denominator) <= 2.220446049250313e-16:
    return Shadow([], 0.0, 0.0)
  orient = obstruction.orientation
  object_width_axis = (math.sin(orient), math.cos(orient))
  object_depth_axis = (math.cos(orient), -math.sin(orient))
  corners: list[Point] = []
  for width_sign, depth_sign in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)):
    base_x = obstruction.center_x + width_sign * obstruction.width / 2 * object_width_axis[0] + depth_sign * obstruction.depth / 2 * object_depth_axis[0]
    base_y = obstruction.center_y + width_sign * obstruction.width / 2 * object_width_axis[1] + depth_sign * obstruction.depth / 2 * object_depth_axis[1]
    base_z = -math.tan(inclination) * (base_x * math.sin(roof_azimuth) + base_y * math.cos(roof_azimuth))
    top = (base_x, base_y, base_z + obstruction.height)
    distance = -_dot(normal, top) / denominator
    projected = (top[0] + ray[0] * distance, top[1] + ray[1] * distance, top[2] + ray[2] * distance)
    corners.append((_dot(projected, width_axis), _dot(projected, height_axis)))
  total_width = array.panels_n * array.panel_width
  total_height = array.panel_height
  clipped = _clip_to_bounds(corners, -total_width / 2, total_width / 2, -total_height / 2, total_height / 2)
  area = _polygon_area(clipped)
  array_area = total_width * total_height
  return Shadow(clipped, area, area / array_area if array_area > 0 else 0.0)


def calc_shadows(array: SolarSpec, tstamp: float) -> list[Shadow]:
  """Calculate each obstruction's shaded area at one UTC timestamp.

  Args:
    array (SolarSpec): Installation.
    tstamp (float): UTC Unix timestamp.

  Returns:
    list[Shadow]: One result per obstruction.
  """
  elevation, azimuth = _solar_position(array, tstamp)
  return [_project_obstruction_shadow(array, obstruction, elevation, azimuth) for obstruction in array.obstructions]


def calc_day_shadows(array: SolarSpec, tstamp: float) -> list[list[Shadow]]:
  """Calculate obstruction shadows for each hour of the local calendar day.

  Args:
    array (SolarSpec): Installation.
    tstamp (float): UTC Unix timestamp that selects the local date.

  Returns:
    list[list[Shadow]]: 24 lists with the result of :func:`calc_shadows`.
  """
  return [calc_shadows(array, instant.timestamp()) for instant in _day_instants(tstamp, array.timezone)]


def calc_panel_shadows(array: SolarSpec, tstamp: float) -> list[bool]:
  """Return one shade flag per panel for one UTC timestamp.

  A panel is shaded when more than 15 percent of its rectangle is covered by at least one obstruction shadow. Panels are arranged in one row.

  Args:
    array (SolarSpec): Installation.
    tstamp (float): UTC Unix timestamp.

  Returns:
    list[bool]: One flag per panel.
  """
  results = calc_shadows(array, tstamp)
  width, height = array.panel_width, array.panel_height
  total_width = array.panels_n * width
  shaded = []
  for index in range(array.panels_n):
    x_min = -total_width / 2 + index * width
    clipped = (_clip_to_bounds(result.polygon, x_min, x_min + width, -height / 2, height / 2) for result in results)
    shaded.append(any(_polygon_area(polygon) / (width * height) > SHADE_FRACTION_THRESHOLD for polygon in clipped))
  return shaded


def calc_day_panel_shadows(array: SolarSpec, tstamp: float) -> list[list[bool]]:
  """Return the panel shade flags for each hour of the local calendar day.

  Args:
    array (SolarSpec): Installation.
    tstamp (float): UTC Unix timestamp that selects the local date.

  Returns:
    list[list[bool]]: 24 lists of panel flags.
  """
  return [calc_panel_shadows(array, instant.timestamp()) for instant in _day_instants(tstamp, array.timezone)]
