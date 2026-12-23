"""Solar module: PV array model and cloud-based production forecast.

The array model (``SolarArray`` with its ``power``, ``clear_sky`` and shading methods) gives the cloud-free power of an installation.
``SolarForecast`` turns a cloud forecast into PV power: the energy code does no weather I/O, a weather app delivers the clouds (normally through a
named event) and ``SolarArray.clear_sky`` supplies the cloud-free power of the array at a moment.

Example::

  array = SolarArray(50.8, 4.35, 35, 180, 0.4, 0.5, 2.0, 4, -0.004, 45, 25, 0.01, 10, ZoneInfo("Europe/Brussels"), [(0.0, 0.0, 1.0, 1.0, 0.0, 1.0)])
  array.power(1706702400.0, 25.0)

Angles supplied to :class:`SolarArray` and obstruction tuples are in degrees. Timestamps are UTC Unix timestamps. Obstruction tuples contain
``(distance, azimuth, width, depth, orientation, height)``.

Forecast: each slot gets ``clear_sky * SolarArray.cloud_factor(cloud)``, evaluated in the middle of the slot. The result is
read back with ``power_at`` and ``energy``. A forecast older than ``max_age`` seconds counts as stale and reads as unknown.

Payload contract of ``SolarForecast.update``:
  start: Unix timestamp in seconds of the first slot.
  step: Slot length in seconds, from 60 to 86400 (default 3600).
  clouds: Mean cloud cover in percent (0 to 100) for each slot, at most ``self._MAX_SLOTS`` values.

Powers are kW, energies kWh and times Unix seconds.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, ClassVar, NamedTuple

from core.time_util import trunc_to_day

Point = tuple[float, float]
Vector = tuple[float, float, float]
ClearSky = Callable[[int], float]
"""Cloud-free PV power in kW at a Unix timestamp in seconds."""

class Shadow(NamedTuple):
  """Shadow of one obstruction on the array: clipped polygon, area in square metres and fraction of the array.

  Attributes:
    polygon: Obstruction shadow polygon clipped to the panel rectangle.
    area: Area of the clipped shadow in square metres.
    fraction: Fraction of the array covered by the clipped shadow."""

  polygon: list[Point]
  area: float
  fraction: float

@dataclass(frozen=True)
class Obstruction:
  """One fixed rectangular box relative to the centre of the PV array.

  Attributes:
    center_x: East coordinate of the obstruction centre in metres.
    center_y: North coordinate of the obstruction centre in metres.
    width: Obstruction footprint width in metres.
    depth: Obstruction footprint depth in metres.
    orientation: Bearing of the obstruction width axis in radians.
    height: Obstruction height above the roof plane in metres.

  Args:
    center_x (float): East coordinate of the centre in metres.
    center_y (float): North coordinate of the centre in metres.
    width (float): Footprint width in metres.
    depth (float): Footprint depth in metres.
    orientation (float): Bearing of the width axis in radians.
    height (float): Box height in metres above the roof plane."""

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
      Obstruction: Obstruction with east/north coordinates and a radian orientation."""
    azimuth_rad = math.radians(azimuth)
    return cls(distance * math.sin(azimuth_rad), distance * math.cos(azimuth_rad), float(width), float(depth), math.radians(orientation), float(height))

@dataclass(frozen=True, init=False)
class SolarArray:
  """PV array specification; angles are given in degrees and stored in radians.

  Attributes:
    latitude: Latitude in radians.
    longitude: Longitude in degrees.
    panel_tilt: Panel tilt in radians.
    panel_azimuth: Panel azimuth in radians clockwise from north.
    panel_power: Power per panel at 1 kW/m? irradiance.
    panel_width: Panel width in metres.
    panel_height: Panel height in metres.
    panels_n: Number of panels in one row.
    panel_temp_coefficient: Panel power temperature coefficient per degree.
    panel_noct: Nominal operating cell temperature in ?C.
    panel_temp_rated: Rated cell temperature in ?C.
    panel_roof_effect_coeff: Roof heating coefficient.
    inverter_power: Maximum inverter output in kW.
    timezone: Installation time zone.
    obstructions: Fixed obstructions affecting panel shading.
    _SOLAR_CONSTANT: Solar constant used by the irradiance model in kW/m?.
    _DIFFUSE_FRACTION: Fraction of extraterrestrial irradiance treated as diffuse.
    _SHADE_FRACTION_THRESHOLD: Covered panel fraction above which a panel is shaded.
    _CLOUD_LOSS: Maximum fractional power loss under complete cloud cover.

  Args:
    latitude (float): Latitude in degrees.
    longitude (float): Longitude in degrees.
    panel_tilt (float): Panel tilt in degrees.
    panel_azimuth (float): Panel azimuth in degrees clockwise from north.
    panel_power (float): Power per panel for 1 kW/mÃ‚Â² irradiance.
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
    ValueError: ``panels_n`` is not positive."""

  _SOLAR_CONSTANT: ClassVar[float] = 1.361
  _DIFFUSE_FRACTION: ClassVar[float] = 0.1
  _SHADE_FRACTION_THRESHOLD: ClassVar[float] = 0.15
  _CLOUD_LOSS: ClassVar[float] = 0.75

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
    """Initialize the array and convert angular values to the stored units.

    Args:
      latitude: Latitude in degrees.
      longitude: Longitude in degrees.
      panel_tilt: Panel tilt in degrees.
      panel_azimuth: Panel azimuth in degrees clockwise from north.
      panel_power: Power per panel at 1 kW/m? irradiance.
      panel_width: Panel width in metres.
      panel_height: Panel height in metres.
      panels_n: Number of panels in one row.
      panel_temp_coefficient: Panel power temperature coefficient per degree.
      panel_noct: Nominal operating cell temperature in ?C.
      panel_temp_rated: Rated cell temperature in ?C.
      panel_roof_effect_coeff: Roof heating coefficient.
      inverter_power: Maximum inverter output in kW.
      timezone: Installation time zone.
      obstructions: Obstructions or six-value polar tuples.

    Raises:
      ValueError: ``panels_n`` is not positive."""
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

  @staticmethod
  def _day_instants(tstamp: float, zone: tzinfo) -> list[datetime]:
    """Return the UTC hourly instants of the local calendar day containing the timestamp.

    Args:
      tstamp: UTC Unix timestamp.
      zone: Local installation time zone.

    Returns:
      The 24 hourly instants in UTC."""
    local = datetime.fromtimestamp(tstamp, UTC).astimezone(zone)
    start = trunc_to_day(local).astimezone(UTC)
    return [start + timedelta(hours=hour) for hour in range(24)]

  def position(self, tstamp: float) -> tuple[float, float]:
    """Calculate the sun position seen from the array.

    Args:
      tstamp (float): UTC Unix timestamp.

    Returns:
      tuple[float, float]: Elevation and azimuth in degrees."""
    moment = datetime.fromtimestamp(tstamp, UTC)
    day_of_year = moment.timetuple().tm_yday
    latitude = self.latitude
    local_hour = moment.hour + moment.minute / 60 + moment.second / 3600
    b = math.radians((day_of_year - 81.0) * 360.0 / 365.0)
    equation_of_time = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    solar_time = local_hour + (4 * self.longitude + equation_of_time) / 60
    hour_angle = math.radians(15 * (solar_time - 12.0))
    declination = math.radians(23.45) * math.sin(2 * math.pi / 365 * (day_of_year - 81))
    sin_elevation = max(
      -1.0,
      min(1.0, math.sin(latitude) * math.sin(declination) + math.cos(latitude) * math.cos(declination) * math.cos(hour_angle)),
    )
    azimuth = (
      math.atan2(math.sin(hour_angle), math.cos(hour_angle) * math.sin(latitude) - math.tan(declination) * math.cos(latitude)) + math.pi
    ) % (2 * math.pi)
    return math.degrees(math.asin(sin_elevation)), math.degrees(azimuth)

  def power(self, tstamp: float, temp: float) -> float:
    """Calculate the instantaneous PV output in kW.

    Args:
      tstamp (float): UTC Unix timestamp.
      temp (float): Ambient temperature in degrees Celsius.

    Returns:
      float: Output in kW, zero when the sun is below the usable horizon or the panel faces away from the sun."""
    sun_elevation, sun_azimuth = self.position(tstamp)
    if sun_elevation <= 0:
      return 0.0
    zenith = math.radians(90 - sun_elevation)
    cos_incidence = (
      math.cos(zenith) * math.cos(self.panel_tilt)
      + math.sin(zenith) * math.sin(self.panel_tilt) * math.cos(math.radians(sun_azimuth) - self.panel_azimuth)
    )
    if cos_incidence <= 0 or zenith >= math.radians(96.07995):
      return 0.0
    air_mass = 1 / (math.cos(zenith) + 0.50572 * (96.07995 - math.degrees(zenith)) ** -1.6364)
    extraterrestrial = self._SOLAR_CONSTANT * 0.7 ** (air_mass**0.678)
    direct = extraterrestrial * cos_incidence
    if not math.isfinite(direct) or direct <= 0:
      return 0.0
    irradiance = direct + extraterrestrial * self._DIFFUSE_FRACTION
    correction = self.panel_temp_coefficient * (
      temp + ((self.panel_noct - 20) / 800) * irradiance + self.panel_roof_effect_coeff * irradiance - self.panel_temp_rated
    )
    return irradiance * self.panel_power * (1 + correction)

  def clear_sky(self, tstamp: float) -> float:
    """Calculate the cloud-free PV power; the bound method is the ``ClearSky`` callable of ``SolarForecast``.

        The cell temperature is the rated one and the output is limited by the inverter.

    Args:
      tstamp (float): UTC Unix timestamp in seconds.

    Returns:
      float: Power in kW."""
    return max(0.0, min(self.power(tstamp, self.panel_temp_rated), self.inverter_power))

  def day_power(self, tstamp: float) -> tuple[float, list[float]]:
    """Calculate the cloud-free hourly PV output for the local calendar day.

    Args:
      tstamp (float): UTC Unix timestamp that selects the local date.

    Returns:
      tuple[float, list[float]]: Total and 24 inverter-limited hourly kW values."""
    powers = [self.clear_sky(instant.timestamp()) for instant in self._day_instants(tstamp, self.timezone)]
    return sum(powers), powers

  @staticmethod
  def cloud_factor(percent: float) -> float:
    """Return the fraction of the cloud-free power that remains at a cloud cover.

    Args:
      percent (float): Cloud cover 0..100.

    Returns:
      float: Factor from ``1 - _CLOUD_LOSS`` (overcast) to 1 (clear)."""
    return 1 - SolarArray._CLOUD_LOSS * (percent / 100) ** 3

  @staticmethod
  def attenuate(clouds: Sequence[float], max_power: Sequence[float]) -> tuple[float, list[float]]:
    """Apply the cloud attenuation model to hourly maximum power.

    Args:
      clouds (Sequence[float]): Cloud percentages 0..100.
      max_power (Sequence[float]): Cloud-free hourly power in kW.

    Returns:
      tuple[float, list[float]]: Total and attenuated hourly power.

    Raises:
      ValueError: The lengths differ."""
    if len(clouds) != len(max_power):
      raise ValueError("clouds and max_power must have equal lengths")
    powers = [SolarArray.cloud_factor(cloud) * power for cloud, power in zip(clouds, max_power, strict=True)]
    return sum(powers), powers

  @staticmethod
  def attenuate_shaded(clouds: Sequence[float], max_power: Sequence[float], shadows: Sequence[Sequence[bool]]) -> tuple[float, list[float]]:
    """Apply cloud attenuation and panel shading to hourly maximum power.

    Args:
      clouds (Sequence[float]): Cloud percentages 0..100.
      max_power (Sequence[float]): Cloud-free hourly power in kW.
      shadows (Sequence[Sequence[bool]]): One panel-shading flag list per hour.

    Returns:
      tuple[float, list[float]]: Total and adjusted hourly power.

    Raises:
      ValueError: The lengths differ or an hourly shadow list is empty."""
    if len(clouds) != len(max_power) or len(shadows) != len(max_power):
      raise ValueError("clouds, shadows and max_power must have equal lengths")
    powers = []
    for cloud, power, panels in zip(clouds, max_power, shadows, strict=True):
      if not panels:
        raise ValueError("each hourly shadow vector must contain at least one panel")
      unshaded = (len(panels) - sum(1 for flag in panels if flag)) / len(panels)
      powers.append(SolarArray.cloud_factor(cloud) * power * unshaded)
    return sum(powers), powers

  def _obstruction_shadow(self, obstruction: Obstruction, sun_elevation: float, sun_azimuth: float) -> Shadow:
    """Project one obstruction onto the panel plane for the given sun position.

    Args:
      obstruction: Fixed obstruction being projected onto the array.
      sun_elevation: Solar elevation in degrees.
      sun_azimuth: Solar azimuth in degrees clockwise from north.

    Returns:
      The clipped shadow polygon, its area, and its array-area fraction."""

    if sun_elevation <= 0:
      return Shadow([], 0.0, 0.0)
    inclination, roof_azimuth = self.panel_tilt, self.panel_azimuth
    normal, width_axis, height_axis = _Geometry._roof_basis(inclination, roof_azimuth)
    elevation, azimuth = math.radians(sun_elevation), math.radians(sun_azimuth)
    ray = (-math.cos(elevation) * math.sin(azimuth), -math.cos(elevation) * math.cos(azimuth), -math.sin(elevation))
    denominator = _Geometry._dot(normal, ray)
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
      distance = -_Geometry._dot(normal, top) / denominator
      projected = (top[0] + ray[0] * distance, top[1] + ray[1] * distance, top[2] + ray[2] * distance)
      corners.append((_Geometry._dot(projected, width_axis), _Geometry._dot(projected, height_axis)))
    total_width = self.panels_n * self.panel_width
    total_height = self.panel_height
    clipped = _Geometry._clip_to_bounds(corners, -total_width / 2, total_width / 2, -total_height / 2, total_height / 2)
    area = _Geometry._polygon_area(clipped)
    array_area = total_width * total_height
    return Shadow(clipped, area, area / array_area if array_area > 0 else 0.0)

  def shadows(self, tstamp: float) -> list[Shadow]:
    """Calculate each obstruction shaded area at one UTC timestamp.

    Args:
      tstamp (float): UTC Unix timestamp.

    Returns:
      list[Shadow]: One result per obstruction."""
    elevation, azimuth = self.position(tstamp)
    return [self._obstruction_shadow(obstruction, elevation, azimuth) for obstruction in self.obstructions]

  def day_shadows(self, tstamp: float) -> list[list[Shadow]]:
    """Calculate obstruction shadows for each hour of the local calendar day.

    Args:
      tstamp (float): UTC Unix timestamp that selects the local date.

    Returns:
      list[list[Shadow]]: 24 lists with the result of :meth:`shadows`."""
    return [self.shadows(instant.timestamp()) for instant in self._day_instants(tstamp, self.timezone)]

  def panel_shadows(self, tstamp: float) -> list[bool]:
    """Return one shade flag per panel for one UTC timestamp.

        A panel is shaded when more than 15 percent of its rectangle is covered by at least one obstruction shadow. Panels are arranged in one row.

    Args:
      tstamp (float): UTC Unix timestamp.

    Returns:
      list[bool]: One flag per panel."""
    results = self.shadows(tstamp)
    width, height = self.panel_width, self.panel_height
    total_width = self.panels_n * width
    shaded = []
    for index in range(self.panels_n):
      x_min = -total_width / 2 + index * width
      clipped = (_Geometry._clip_to_bounds(result.polygon, x_min, x_min + width, -height / 2, height / 2) for result in results)
      shaded.append(any(_Geometry._polygon_area(polygon) / (width * height) > self._SHADE_FRACTION_THRESHOLD for polygon in clipped))
    return shaded

  def day_panel_shadows(self, tstamp: float) -> list[list[bool]]:
    """Return the panel shade flags for each hour of the local calendar day.

    Args:
      tstamp (float): UTC Unix timestamp that selects the local date.

    Returns:
      list[list[bool]]: 24 lists of panel flags."""
    return [self.panel_shadows(instant.timestamp()) for instant in self._day_instants(tstamp, self.timezone)]

class _Geometry:
  """Vector and polygon helpers for the shadow projection."""

  @staticmethod
  def _dot(a: Vector, b: Vector) -> float:
    """Return the dot product of two three-dimensional vectors.

    Args:
      a: First three-dimensional vector.
      b: Second three-dimensional vector.

    Returns:
      The roof normal and the two basis vectors."""

    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

  @staticmethod
  def _roof_basis(inclination: float, azimuth: float) -> tuple[Vector, Vector, Vector]:
    """Return the roof normal and its width and height basis vectors.

    Args:
      inclination: Roof inclination in radians.
      azimuth: Roof azimuth in radians clockwise from north.

    Returns:
      The dot product of the two vectors."""

    normal = (math.sin(inclination) * math.sin(azimuth), math.sin(inclination) * math.cos(azimuth), math.cos(inclination))
    width_axis = (math.cos(azimuth), -math.sin(azimuth), 0.0)
    height_axis = (math.cos(inclination) * math.sin(azimuth), math.cos(inclination) * math.cos(azimuth), -math.sin(inclination))
    return normal, width_axis, height_axis

  @staticmethod
  def _clip_half_plane(polygon: list[Point], axis: int, bound: float, keep_greater: bool) -> list[Point]:
    """Clip a polygon against one axis-aligned half-plane.

    Args:
      polygon: Polygon represented by two-dimensional points.
      axis: Coordinate index to clip, zero for x or one for y.
      bound: Coordinate boundary for the clipping half-plane.
      keep_greater: Whether points on the greater side of the boundary are retained.

    Returns:
      The clipped polygon, or an empty list when no area remains."""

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

  @staticmethod
  def _clip_to_bounds(polygon: list[Point], x_min: float, x_max: float, y_min: float, y_max: float) -> list[Point]:
    """Clip a polygon to an axis-aligned rectangle.

    Args:
      polygon: Polygon represented by two-dimensional points.
      x_min: Minimum x coordinate.
      x_max: Maximum x coordinate.
      y_min: Minimum y coordinate.
      y_max: Maximum y coordinate.

    Returns:
      The polygon clipped to the requested bounds."""

    clipped = _Geometry._clip_half_plane(polygon, 0, x_min, True)
    clipped = _Geometry._clip_half_plane(clipped, 0, x_max, False)
    clipped = _Geometry._clip_half_plane(clipped, 1, y_min, True)
    return _Geometry._clip_half_plane(clipped, 1, y_max, False)

  @staticmethod
  def _polygon_area(polygon: list[Point]) -> float:
    """Return the absolute area of a two-dimensional polygon.

    Args:
      polygon: Polygon represented by two-dimensional points.

    Returns:
      The absolute polygon area in square coordinate units."""

    if len(polygon) < 3:
      return 0.0
    area = 0.0
    for index, (x, y) in enumerate(polygon):
      next_x, next_y = polygon[(index + 1) % len(polygon)]
      area += x * next_y - next_x * y
    return abs(area) / 2

# -----------------------------------------------------------------------------
# FORECAST
# -----------------------------------------------------------------------------
class SolarForecast:
  """Latest PV forecast as equal slots.

  Attributes:
    clear_sky: Callable returning cloud-free PV power in kW for a timestamp.
    max_age: Maximum forecast age in seconds.
    _start: Internal. Unix timestamp at the start of the forecast.
    _step: Internal. Forecast slot length in seconds.
    _kw: Internal. Forecast power in kW for each slot.
    _received: Internal. Unix timestamp when the forecast was received.
    _MAX_SLOTS: Maximum number of cloud slots accepted in one payload.
    _MIN_STEP: Minimum forecast slot length in seconds.
    _MAX_STEP: Maximum forecast slot length in seconds.
    _DEFAULT_STEP: Default forecast slot length in seconds.
    _PANEL_KEYS: Required settings carried by every solar topology device."""

  _MAX_SLOTS: ClassVar[int] = 400
  _MIN_STEP: ClassVar[int] = 60
  _MAX_STEP: ClassVar[int] = 86400
  _DEFAULT_STEP: ClassVar[int] = 3600
  _PANEL_KEYS: ClassVar[frozenset[str]] = frozenset(
    {
      "panel_tilt",
      "panel_azimuth",
      "panel_power",
      "panel_width",
      "panel_height",
      "panels_n",
      "panel_temp_coefficient",
      "panel_noct",
      "panel_temp_rated",
      "panel_roof_effect_coeff",
    }
  )

  def __init__(self, clear_sky: ClearSky, max_age: int = 6 * 3600) -> None:
    """Create an empty forecast.

    Args:
      clear_sky (ClearSky): Cloud-free PV power in kW at a Unix timestamp in seconds.
      max_age (int): Seconds after which the forecast is stale."""
    self.clear_sky = clear_sky
    self.max_age = max_age
    self._start = 0
    self._step = self._DEFAULT_STEP
    self._kw: list[float] = []
    self._received = 0

  @classmethod
  def from_topology(cls, topology: Mapping[str, Any], latitude: float, longitude: float, zone: tzinfo, max_age: int = 6 * 3600) -> SolarForecast | None:
    """Create the forecast from the ``solar`` devices of an energy topology.

        Each solar device carries the complete ``self._PANEL_KEYS`` values in its ``settings``; there are no defaults. The cloud-free power of the devices
        on one inverter is summed and limited by that inverter ``power_out_max``.

    Args:
      topology (Mapping[str, Any]): Energy topology with ``solar`` and ``inverter`` devices.
      latitude (float): Latitude in degrees.
      longitude (float): Longitude in degrees.
      zone (tzinfo): Installation time zone.
      max_age (int): Seconds after which the forecast is stale.

    Returns:
      SolarForecast | None: The forecast, None when the topology has no solar devices.

    Raises:
      ValueError: A solar device lacks panel values, has unknown ones, or names an unknown inverter."""
    solar: Mapping[str, Mapping[str, Any]] = topology.get("solar") or {}
    if not solar:
      return None
    inverters: Mapping[str, Mapping[str, Any]] = topology.get("inverter") or {}
    limits: dict[str, float] = {}
    for name, device in solar.items():
      values = device.get("settings") or {}
      missing, unknown = cls._PANEL_KEYS - values.keys(), values.keys() - cls._PANEL_KEYS
      if missing or unknown:
        raise ValueError(f"solar {name!r}: missing {sorted(missing)}, unknown {sorted(unknown)}")
      inverter_id = device.get("inverter")
      inverter = inverters.get(inverter_id) if isinstance(inverter_id, str) else None
      if not isinstance(inverter_id, str) or inverter is None:
        raise ValueError(f"solar {name!r}: unknown inverter {inverter_id!r}")
      limits[inverter_id] = float(inverter["settings"]["power_out_max"])
    curves: dict[str, list[ClearSky]] = {}
    for device in solar.values():
      array = SolarArray(latitude, longitude, timezone=zone, obstructions=[], **device["settings"], inverter_power=limits[device["inverter"]])
      curves.setdefault(device["inverter"], []).append(array.clear_sky)

    def _clear_sky(moment: int) -> float:
      """Return the combined cloud-free power of all configured inverter groups.

      Args:
        moment: Unix timestamp in seconds for the requested moment.

      Returns:
        The combined cloud-free power in kW."""

      return sum(min(sum(curve(moment) for curve in group), limits[inverter_id]) for inverter_id, group in curves.items())

    return cls(_clear_sky, max_age)

  def update(self, payload: Mapping[str, Any], received: int) -> None:
    """Replace the forecast. An invalid payload leaves the current forecast untouched.

    Args:
      payload (Mapping[str, Any]): Clouds following the payload contract of this module.
      received (int): Unix timestamp in seconds of the moment the forecast arrived.

    Raises:
      ValueError: The payload breaks the contract; the message names the first problem."""
    start, step, clouds = payload.get("start"), payload.get("step", self._DEFAULT_STEP), payload.get("clouds")
    if not isinstance(start, (int, float)) or isinstance(start, bool) or int(start) < 0:
      raise ValueError("solar forecast start must be a Unix timestamp in seconds")
    if not isinstance(step, int) or isinstance(step, bool) or not self._MIN_STEP <= step <= self._MAX_STEP:
      raise ValueError(f"solar forecast step must be an integer from {self._MIN_STEP} to {self._MAX_STEP} seconds")
    if not isinstance(clouds, (list, tuple)) or not 0 < len(clouds) <= self._MAX_SLOTS:
      raise ValueError(f"solar forecast clouds must be a list of 1 to {self._MAX_SLOTS} values")
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100 for value in clouds):
      raise ValueError("solar forecast clouds must be percentages from 0 to 100")
    first = int(start)
    kw = [max(0.0, self.clear_sky(first + index * step + step // 2)) * SolarArray.cloud_factor(cloud) for index, cloud in enumerate(clouds)]
    if not all(math.isfinite(value) for value in kw):
      raise ValueError("solar forecast clear_sky gave a value that is not finite")
    self._start, self._step, self._kw, self._received = first, step, kw, received

  def is_current(self, now: int) -> bool:
    """Return True when a forecast exists and is not older than ``max_age``.

    Args:
      now: Current Unix timestamp in seconds."""
    return bool(self._kw) and now - self._received <= self.max_age

  def power_at(self, moment: int, now: int | None = None) -> float | None:
    """Return the forecast power in kW of the slot holding the moment, None when stale or outside the forecast.

    Args:
      moment (int): Unix timestamp in seconds.
      now (int | None): Unix timestamp in seconds used for staleness; defaults to ``moment``."""
    if not self.is_current(moment if now is None else now):
      return None
    index = (moment - self._start) // self._step
    return self._kw[index] if 0 <= index < len(self._kw) else None

  def energy(self, start: int, end: int, now: int) -> float | None:
    """Return the forecast energy in kWh between two moments, None when stale or when the forecast does not cover the whole span.

    Args:
      start (int): Unix timestamp in seconds of the span start.
      end (int): Unix timestamp in seconds of the span end, after ``start``.
      now (int): Unix timestamp in seconds used for staleness."""
    covered_end = self._start + self._step * len(self._kw)
    if not self.is_current(now) or end <= start or start < self._start or end > covered_end:
      return None
    total = 0.0
    for index, power in enumerate(self._kw):
      slot_start = self._start + index * self._step
      overlap = min(end, slot_start + self._step) - max(start, slot_start)
      if overlap > 0:
        total += power * overlap / 3600
    return total
