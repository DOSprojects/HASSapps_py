"""Astronomical helper library for almanac calculations.

Provides timezone-aware astronomical time handling, planetary and lunar position calculations, coordinate transformations and Sun/Moon rise, set,
transit, culmination and phase calculations. Angles are expressed in radians unless a name or field says otherwise.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import NamedTuple

from .data import MOON_ARGS_LAT, MOON_ARGS_LON, MOON_COEFF_LAT, MOON_COEFF_LON, PLUTO_ARG, PLUTO_LAT, PLUTO_LON, PLUTO_RAD, VSOP87

PI = math.pi
HALFPI = math.pi / 2
TWOPI = 2 * math.pi
SECS_IN_DAY = 86400.0
J2000 = 2451545.0
EARTH_OBLIQUITY = 0.409035
PLANETS = ("earth", "mercury", "venus", "mars", "jupiter", "saturn", "uranus", "neptunus", "pluto")
_MAX_ORDER = {"L": 5, "B": 4, "R": 5}


class Ecliptic(NamedTuple):
  """Ecliptic coordinates in radians with the radius vector in astronomical units (kilometers for the Moon)."""

  latitude: float
  longitude: float
  radiusvector: float


class Equatorial(NamedTuple):
  """Equatorial coordinates in radians."""

  declination: float
  rightascension: float


class Horizontal(NamedTuple):
  """Local altitude and azimuth in radians."""

  altitude: float
  azimuth: float


class BodyData(NamedTuple):
  """Geocentric distance with ecliptic, equatorial and horizontal coordinates of a body."""

  distance: float
  equatorial: Equatorial
  horizontal: Horizontal


class MoonTimes(NamedTuple):
  """Moon rise, set and culmination."""

  rise: AstroTime
  set: AstroTime
  culm: AstroTime


class MoonPhase(NamedTuple):
  """Lunar age in days and the index of the eight phases."""

  age: float
  phase: int


def au_to_km(value: float) -> float:
  """Convert astronomical units to kilometers.

  Args:
    value (float): Distance in astronomical units.

  Returns:
    float: Distance in kilometers.
  """
  return value * 149597871


def km_to_au(value: float) -> float:
  """Convert kilometers to astronomical units.

  Args:
    value (float): Distance in kilometers.

  Returns:
    float: Distance in astronomical units.
  """
  return value / 149597871


@dataclass(frozen=True)
class AstroObserver:
  """Observer location and local-horizon correction parameters.

  Args:
    latitude_deg (float): Latitude in degrees.
    longitude_deg (float): Longitude in degrees.
    latitude (float): Latitude in radians.
    longitude (float): Longitude in radians.
    elevation (float): Elevation in meters.
    obscuring_distance (float): Horizon obstruction distance in meters.
    obscuring_height (float): Horizon obstruction height in meters.
    observeradjustment (float): Combined horizon adjustment in radians.
  """

  latitude_deg: float
  longitude_deg: float
  latitude: float
  longitude: float
  elevation: float
  obscuring_distance: float
  obscuring_height: float
  observeradjustment: float

  @classmethod
  def create(cls, latitude: float, longitude: float, elevation: float = 0.0, obscuring_distance: float = 0.0, obscuring_height: float = 0.0) -> AstroObserver:
    """Create an observer with geographic position and horizon obstruction data.

    Args:
      latitude (float): Latitude in degrees, clamped to [-89.8, 89.8].
      longitude (float): Longitude in degrees.
      elevation (float): Elevation above sea level in meters.
      obscuring_distance (float): Distance to a horizon obstruction in meters.
      obscuring_height (float): Obstruction height in meters.

    Returns:
      AstroObserver: Observer with degree and radian coordinates.
    """
    lat = max(-89.8, min(89.8, latitude))
    theta1 = 0.0 if elevation <= 0.1 else math.acos(6356900.0 / (6356900.0 + elevation))
    theta2 = 0.0
    if obscuring_distance > 0.1 and obscuring_height > 0.1:
      theta2 = math.atan2(abs(obscuring_height), obscuring_distance)
    return cls(
      float(lat),
      float(longitude),
      math.radians(lat),
      math.radians(longitude),
      float(elevation),
      float(obscuring_distance),
      float(obscuring_height),
      theta1 - theta2,
    )


@dataclass(frozen=True)
class AstroTime:
  """Timezone-aware time value with precomputed astronomical time scales.

  Args:
    d (datetime): Local timezone-aware date and time.
    ts (int): UTC Unix timestamp in seconds.
    tzoffset (int): Local UTC offset in minutes.
    jd (float): Julian date.
    t (float): Julian centuries from J2000.0; ``t_2`` to ``t_4`` are its powers.
    rho (float): ``t`` divided by 10; ``rho_2`` to ``rho_5`` are its powers.
    gmst0 (float): Greenwich mean sidereal time at midnight in radians.
  """

  d: datetime
  ts: int
  tzoffset: int
  jd: float
  t: float
  t_2: float
  t_3: float
  t_4: float
  rho: float
  rho_2: float
  rho_3: float
  rho_4: float
  rho_5: float
  gmst0: float

  @classmethod
  def create(cls, value: datetime | float | None = None, tz: tzinfo = UTC) -> AstroTime:
    """Create an astronomical time.

    Args:
      value (datetime | float | None): ``None`` for now, an aware datetime, a naive local datetime in ``tz`` or a Unix timestamp.
      tz (tzinfo): Time zone of the local representation.

    Returns:
      AstroTime: Time with UTC based Julian date fields and the preserved local zone.

    Raises:
      TypeError: The value type is not supported.
    """
    if value is None:
      d = datetime.now(UTC).astimezone(tz)
    elif isinstance(value, datetime):
      d = value.astimezone(tz) if value.tzinfo is not None else value.replace(tzinfo=tz)
    elif isinstance(value, (int, float)):
      d = datetime.fromtimestamp(value, UTC).astimezone(tz)
    else:
      raise TypeError("Expected None, a datetime or a Unix timestamp")
    utc = d.astimezone(UTC)
    year, month = utc.year, utc.month
    day = utc.day + (utc.hour + (utc.minute + (utc.second + utc.microsecond / 1e6) / 60) / 60) / 24
    if month <= 2:
      year -= 1
      month += 12
    a = year // 100
    b = 2 - a + a // 4
    jd = math.floor(365.25 * (year + 4716)) + math.floor(30.6001 * (month + 1)) + day + b - 1524.5
    t = (jd - J2000) / 36525
    rho = t / 10
    offset = d.utcoffset() or timedelta(0)
    return cls(
      d,
      round(utc.timestamp()),
      int(offset.total_seconds() // 60),
      jd,
      t,
      t**2,
      t**3,
      t**4,
      rho,
      rho**2,
      rho**3,
      rho**4,
      rho**5,
      4.894961 + 6.300388 * (jd - J2000),
    )

  @property
  def tz(self) -> tzinfo:
    """Time zone of the local representation."""
    return self.d.tzinfo or UTC

  def add_seconds(self, seconds: float) -> AstroTime:
    """Return a time shifted by an elapsed number of seconds.

    Args:
      seconds (float): Seconds to add, resolved to milliseconds.

    Returns:
      AstroTime: Shifted time in the same zone.
    """
    shifted = self.d.astimezone(UTC) + timedelta(milliseconds=round(seconds * 1000))
    return AstroTime.create(shifted, self.tz)

  def trunc_to_day(self) -> AstroTime:
    """Return midnight of the local calendar date.

    Returns:
      AstroTime: Local midnight in the same zone.
    """
    return AstroTime.create(datetime(self.d.year, self.d.month, self.d.day, tzinfo=self.tz), self.tz)

  def sidereal_time(self, longitude: float) -> float:
    """Return the local sidereal time.

    Args:
      longitude (float): Observer longitude in radians.

    Returns:
      float: Sidereal time in radians.
    """
    return (self.gmst0 + longitude) % TWOPI


def jd_to_jc(value: float) -> float:
  """Convert a Julian date to Julian centuries from J2000.0.

  Args:
    value (float): Julian date.

  Returns:
    float: Julian centuries.
  """
  return (value - J2000) / 36525.0


def jc_to_jd(value: float) -> float:
  """Convert Julian centuries from J2000.0 to a Julian date.

  Args:
    value (float): Julian centuries.

  Returns:
    float: Julian date.
  """
  return value * 36525.0 + J2000


# -----------------------------------------------------------------------------
# COORDINATE TRANSFORMATIONS
# -----------------------------------------------------------------------------
def ecliptic_to_equatorial(ecliptic_lat: float, ecliptic_lon: float) -> Equatorial:
  """Convert ecliptic latitude and longitude in radians to equatorial coordinates.

  Args:
    ecliptic_lat (float): Ecliptic latitude.
    ecliptic_lon (float): Ecliptic longitude.

  Returns:
    Equatorial: Declination and right ascension.
  """
  sin_e, cos_e = math.sin(EARTH_OBLIQUITY), math.cos(EARTH_OBLIQUITY)
  declination = math.asin(math.sin(ecliptic_lat) * cos_e + math.cos(ecliptic_lat) * sin_e * math.sin(ecliptic_lon))
  rightascension = math.atan2(math.sin(ecliptic_lon) * cos_e - math.tan(ecliptic_lat) * sin_e, math.cos(ecliptic_lon))
  return Equatorial(declination, rightascension)


def equatorial_to_local(observer: AstroObserver, time: AstroTime, declination: float, rightascension: float) -> Horizontal:
  """Convert equatorial coordinates to local altitude and azimuth in radians.

  Args:
    observer (AstroObserver): Observer.
    time (AstroTime): Moment of observation.
    declination (float): Declination in radians.
    rightascension (float): Right ascension in radians.

  Returns:
    Horizontal: Altitude and azimuth.
  """
  phi = observer.latitude
  hour = time.sidereal_time(observer.longitude) - rightascension
  altitude = math.asin(math.sin(phi) * math.sin(declination) + math.cos(phi) * math.cos(declination) * math.cos(hour))
  azimuth = math.atan2(math.sin(hour), math.cos(hour) * math.sin(phi) - math.tan(declination) * math.cos(phi)) + PI
  return Horizontal(altitude, azimuth)


def ecliptic_to_local(observer: AstroObserver, time: AstroTime, ecliptic_latitude: float, ecliptic_longitude: float) -> Horizontal:
  """Convert ecliptic coordinates to local altitude and azimuth in radians.

  Args:
    observer (AstroObserver): Observer.
    time (AstroTime): Moment of observation.
    ecliptic_latitude (float): Ecliptic latitude in radians.
    ecliptic_longitude (float): Ecliptic longitude in radians.

  Returns:
    Horizontal: Altitude and azimuth.
  """
  eq = ecliptic_to_equatorial(ecliptic_latitude, ecliptic_longitude)
  return equatorial_to_local(observer, time, eq.declination, eq.rightascension)


# -----------------------------------------------------------------------------
# PLANETS AND PLUTO
# -----------------------------------------------------------------------------
def _series_value(planet: str, component: str, time: AstroTime) -> float:
  tables = VSOP87[planet][component]
  rho_powers = (1.0, time.rho, time.rho_2, time.rho_3, time.rho_4, time.rho_5)
  total = 0.0
  for order in range(min(_MAX_ORDER[component], len(tables) - 1) + 1):
    total += sum(a * math.cos(b + c * time.rho) for a, b, c in tables[order]) * rho_powers[order]
  return total / 100000000.0


def _pluto_angles(time: AstroTime) -> tuple[float, float, float]:
  return 0.599521 + 52.96909695 * time.t, 0.874061 + 21.32990964 * time.t, 4.170639 + 2.53002928 * time.t


def _pluto_sum(coefficients: tuple[tuple[float, ...], ...], j: float, s: float, p: float, degrees: bool) -> float:
  total = 0.0
  for (aj, as_, ap), (sin_c, cos_c) in zip(PLUTO_ARG, coefficients, strict=True):
    alpha = aj * j + as_ * s + ap * p
    if degrees:
      alpha = math.radians(alpha)
    total += sin_c * math.sin(alpha) + cos_c * math.cos(alpha)
  return total


def ecliptic_latitude(planet: str, time: AstroTime) -> float:
  """Return a planet's ecliptic latitude in radians.

  Args:
    planet (str): Lowercase planet name, see ``PLANETS``.
    time (AstroTime): Moment.

  Returns:
    float: Latitude in radians.
  """
  if planet == "pluto":
    return math.radians(_pluto_sum(PLUTO_LAT, *_pluto_angles(time), degrees=False) / 1000000.0 - 3.908239)
  return _series_value(planet, "B", time)


def ecliptic_longitude(planet: str, time: AstroTime) -> float:
  """Return a planet's normalized ecliptic longitude in radians.

  Args:
    planet (str): Lowercase planet name, see ``PLANETS``.
    time (AstroTime): Moment.

  Returns:
    float: Longitude in radians in [0, 2π).
  """
  if planet == "pluto":
    total = _pluto_sum(PLUTO_LON, *_pluto_angles(time), degrees=False)
    return math.radians(total / 1000000.0 + (238.958116 + 144.96 * time.t)) % TWOPI
  return _series_value(planet, "L", time) % TWOPI


def radius_vector(planet: str, time: AstroTime) -> float:
  """Return a planet's radius vector in astronomical units.

  Args:
    planet (str): Lowercase planet name, see ``PLANETS``.
    time (AstroTime): Moment.

  Returns:
    float: Distance to the Sun in astronomical units.
  """
  if planet == "pluto":
    j, s, p = 34.35 + 3034.9057 * time.t, 50.08 + 1222.1138 * time.t, 238.96 + 144.9600 * time.t
    return _pluto_sum(PLUTO_RAD, j, s, p, degrees=True) / 10000000.0 + 40.7241346
  return _series_value(planet, "R", time)


def celestial_data(planet: str, time: AstroTime) -> Ecliptic:
  """Return a planet's heliocentric ecliptic coordinates and radius vector.

  Args:
    planet (str): Lowercase planet name, see ``PLANETS``.
    time (AstroTime): Moment.

  Returns:
    Ecliptic: Latitude, longitude and radius vector.
  """
  return Ecliptic(ecliptic_latitude(planet, time), ecliptic_longitude(planet, time), radius_vector(planet, time))


def _geocentric(observer: AstroObserver, time: AstroTime, body: Ecliptic, earth: Ecliptic) -> BodyData:
  x = body.radiusvector * math.cos(body.latitude) * math.cos(body.longitude) - earth.radiusvector * math.cos(earth.latitude) * math.cos(earth.longitude)
  y = body.radiusvector * math.cos(body.latitude) * math.sin(body.longitude) - earth.radiusvector * math.cos(earth.latitude) * math.sin(earth.longitude)
  z = body.radiusvector * math.sin(body.latitude) - earth.radiusvector * math.sin(earth.latitude)
  eq = ecliptic_to_equatorial(math.atan2(z, math.hypot(x, y)), math.atan2(y, x))
  return BodyData(math.sqrt(x * x + y * y + z * z), eq, equatorial_to_local(observer, time, eq.declination, eq.rightascension))


def calc_planet_all(observer: AstroObserver, time: AstroTime, planet_data: Ecliptic, earth_data: Ecliptic) -> BodyData:
  """Calculate geocentric, equatorial and local data for a planet.

  Args:
    observer (AstroObserver): Observer.
    time (AstroTime): Moment.
    planet_data (Ecliptic): Heliocentric data of the planet.
    earth_data (Ecliptic): Heliocentric data of the Earth.

  Returns:
    BodyData: Distance in astronomical units with equatorial and horizontal coordinates in radians.
  """
  return _geocentric(observer, time, planet_data, earth_data)


# -----------------------------------------------------------------------------
# SUN
# -----------------------------------------------------------------------------
def _sun_mean_anomaly(t: AstroTime) -> float:
  return (6.2401 + 628.30196 * t.t - 0.00000268 * t.t_2 + t.t_3 / 427431.13) % TWOPI


def _earth_eccentricity(t: AstroTime) -> float:
  return 0.016708634 - t.t * (0.000042037 + 0.0000001267 * t.t)


def _earth_eccentricity_factor(t: AstroTime) -> float:
  return 1.0 - 0.002516 * t.t - 0.0000074 * t.t_2


def sun_celestial_data(earth_data: Ecliptic) -> Ecliptic:
  """Return the Sun's ecliptic coordinates and radius vector derived from Earth data.

  Args:
    earth_data (Ecliptic): Heliocentric data of the Earth.

  Returns:
    Ecliptic: Geocentric Sun coordinates.
  """
  return Ecliptic(-earth_data.latitude, (earth_data.longitude + PI) % TWOPI, earth_data.radiusvector)


def calc_sun_all(observer: AstroObserver, time: AstroTime, sun_data: Ecliptic, earth_data: Ecliptic) -> BodyData:
  """Calculate the Sun's equatorial and local data.

  Args:
    observer (AstroObserver): Observer.
    time (AstroTime): Moment.
    sun_data (Ecliptic): Result of :func:`sun_celestial_data`.
    earth_data (Ecliptic): Heliocentric data of the Earth.

  Returns:
    BodyData: Distance in astronomical units with equatorial and horizontal coordinates in radians.
  """
  return _geocentric(observer, time, sun_data, earth_data)


def _sun_apparent_longitude(century: float) -> float:
  omega = math.radians(125.04 - 1934.136 * century)
  l0 = math.radians(280.46646 + century * (36000.76983 + century * 0.0003032))
  return l0 - math.radians(0.00569) - math.radians(0.00478) * math.sin(omega)


def sun_declination(time: AstroTime) -> float:
  """Return the Sun's apparent declination in radians.

  Args:
    time (AstroTime): Moment.

  Returns:
    float: Declination.
  """
  return math.asin(math.sin(EARTH_OBLIQUITY) * math.sin(_sun_apparent_longitude(time.t)))


def sun_right_ascension(time: AstroTime) -> float:
  """Return the Sun's apparent right ascension in radians.

  Args:
    time (AstroTime): Moment.

  Returns:
    float: Right ascension.
  """
  lam = _sun_apparent_longitude(time.t)
  return math.atan2(math.cos(EARTH_OBLIQUITY) * math.sin(lam), math.cos(lam))


def sun_equation_of_time(time: AstroTime) -> float:
  """Return the equation of time in minutes.

  Args:
    time (AstroTime): Moment.

  Returns:
    float: Minutes.
  """
  l0 = math.radians((280.46646 + time.t * (36000.76983 + time.t * 0.0003032)) % 360.0)
  e = _earth_eccentricity(time)
  m = _sun_mean_anomaly(time)
  y = math.tan(EARTH_OBLIQUITY / 2) ** 2
  eq = y * math.sin(2 * l0) - 2 * e * math.sin(m) + 4 * e * y * math.sin(m) * math.cos(2 * l0) - 0.5 * y**2 * math.sin(4 * l0) - 1.25 * e**2 * math.sin(2 * m)
  return 4.0 * math.degrees(eq)


# -----------------------------------------------------------------------------
# MOON
# -----------------------------------------------------------------------------
def moon_mean_longitude(time: AstroTime) -> float:
  """Return the Moon's mean longitude in radians."""
  return (3.810340 + 8399.709112 * time.t - 0.0000275518 * time.t_2 + time.t_3 / 9404.5 - time.t_3 / 1137849.9) % TWOPI


def moon_mean_elongation(time: AstroTime) -> float:
  """Return the Moon's mean elongation from the Sun in radians."""
  return (5.198467 + 7771.377145 * time.t - 0.0000328454 * time.t_2 + time.t_3 / 9527.2 - time.t_4 / 1973356.5) % TWOPI


def moon_mean_anomaly(time: AstroTime) -> float:
  """Return the Moon's mean anomaly in radians."""
  return (2.355556 + 8328.691425 * time.t + 0.0001525662 * time.t_2 + time.t_3 / 1216.5 - time.t_4 / 256772.8) % TWOPI


def moon_argument_of_latitude(time: AstroTime) -> float:
  """Return the Moon's argument of latitude in radians."""
  return (1.627905 + 8433.466158 * time.t - 0.0000637726 * time.t_2 - time.t_3 / 61540.3 + time.t_4 / 15067602.0) % TWOPI


def moon_ecliptic_latitude(time: AstroTime) -> float:
  """Return the Moon's ecliptic latitude in radians."""
  ldash, d, m = moon_mean_longitude(time), moon_mean_elongation(time), _sun_mean_anomaly(time)
  mdash, f, e = moon_mean_anomaly(time), moon_argument_of_latitude(time), _earth_eccentricity_factor(time)
  a1 = (119.75 + 131.849 * time.t) % TWOPI
  a3 = (313.45 + 481266.484 * time.t) % TWOPI
  sigma = 0.0
  for (kd, km, kmdash, kf), coeff in zip(MOON_ARGS_LAT, MOON_COEFF_LAT, strict=True):
    term = coeff * math.sin(kd * d + km * m + kmdash * mdash + kf * f)
    if km != 0:
      term *= e
    sigma += term
  sigma = (
    math.radians(sigma)
    - 39.008109 * math.sin(ldash)
    + 6.667158 * math.sin(a3)
    + 3.054326 * math.sin(a1 - f)
    + 3.054326 * math.sin(a1 + f)
    + 2.216568 * math.sin(ldash - mdash)
    - 2.007129 * math.sin(ldash + mdash)
  )
  return sigma / 1000000


def moon_ecliptic_longitude(time: AstroTime) -> float:
  """Return the Moon's normalized ecliptic longitude in radians."""
  ldash, d, m = moon_mean_longitude(time), moon_mean_elongation(time), _sun_mean_anomaly(time)
  mdash, f, e = moon_mean_anomaly(time), moon_argument_of_latitude(time), _earth_eccentricity_factor(time)
  a1 = (2.090032 + 2.301199 * time.t) % TWOPI
  a2 = (0.926595 + 8364.739848 * time.t) % TWOPI
  sigma = 0.0
  for (kd, km, kmdash, kf), (sin_c, _) in zip(MOON_ARGS_LON, MOON_COEFF_LON, strict=True):
    term = sin_c * math.sin(kd * d + km * m + kmdash * mdash + kf * f)
    if abs(km) == 1:
      term *= e
    elif abs(km) == 2:
      term *= e * e
    sigma += term
  sigma = math.radians(sigma) + 69.080132 * math.sin(a1) + 34.243360 * math.sin(ldash - f) + 5.550147 * math.sin(a2)
  return (ldash + sigma / 1000000) % TWOPI


def moon_radius_vector(time: AstroTime) -> float:
  """Return the Moon's geocentric radius vector in kilometers."""
  d, m, mdash = moon_mean_elongation(time), _sun_mean_anomaly(time), moon_mean_anomaly(time)
  f, e = moon_argument_of_latitude(time), _earth_eccentricity_factor(time)
  sigma = 0.0
  for (kd, km, kmdash, kf), (_, cos_c) in zip(MOON_ARGS_LON, MOON_COEFF_LON, strict=True):
    term = cos_c * math.cos(kd * d + km * m + kmdash * mdash + kf * f)
    if km != 0:
      term *= e
    sigma += term
  return 385000.56 + sigma / 1000


def moon_celestial_data(time: AstroTime) -> Ecliptic:
  """Return the Moon's ecliptic coordinates in radians and geocentric distance in kilometers.

  Args:
    time (AstroTime): Moment.

  Returns:
    Ecliptic: Latitude, longitude and radius vector in kilometers.
  """
  return Ecliptic(moon_ecliptic_latitude(time), moon_ecliptic_longitude(time), moon_radius_vector(time))


def moon_radius_vector_to_horizontal_parallax(radiusvector: float) -> float:
  """Convert a lunar radius vector in kilometers to a horizontal parallax in radians."""
  return math.asin(6378.14 / radiusvector)


def calc_moon_all(observer: AstroObserver, time: AstroTime) -> BodyData:
  """Calculate the Moon's equatorial and local data.

  Args:
    observer (AstroObserver): Observer.
    time (AstroTime): Moment.

  Returns:
    BodyData: Distance in kilometers with equatorial and horizontal coordinates in radians.
  """
  md = moon_celestial_data(time)
  eq = ecliptic_to_equatorial(md.latitude, md.longitude)
  return BodyData(md.radiusvector, eq, equatorial_to_local(observer, time, eq.declination, eq.rightascension))


# -----------------------------------------------------------------------------
# RISE, SET, TRANSIT AND CULMINATION
# -----------------------------------------------------------------------------
def _refraction_at_zenith(zenith: float) -> float:
  elevation = HALFPI - zenith
  if elevation >= 1.48:
    return 0.0
  te = math.tan(elevation)
  if elevation > 0.087:
    correction = 58.1 / te - 0.07 / te**3 + 0.000086 / te**5
  elif elevation > -0.01003564:
    deg = math.degrees(elevation)
    step1 = -12.79 + deg * 0.711
    step2 = 103.4 + deg * step1
    step3 = -518.2 + deg * step2
    correction = 1735.0 + deg * step3
  else:
    correction = -20.774 / te
  return correction * TWOPI / 1296000.0


def _event_time(time: AstroTime, midnight: AstroTime, fraction: float) -> AstroTime:
  utc_instant = midnight.d.astimezone(UTC) + timedelta(milliseconds=round(fraction * SECS_IN_DAY * 1000))
  return AstroTime.create(utc_instant, time.tz)


def _interpolate_angle(n: float, previous: float, current: float, following: float) -> float:
  first = (current - previous + PI) % TWOPI - PI
  second = (following - current + PI) % TWOPI - PI
  return current + n * (first + second + n * (second - first)) / 2


def _observer_rho(observer: AstroObserver) -> tuple[float, float]:
  flattening = 0.99664719
  u = math.atan(flattening * math.tan(observer.latitude))
  sinphi = flattening * math.sin(u) + observer.elevation / 6356900.0 * math.sin(observer.latitude)
  cosphi = math.cos(u) + observer.elevation / 6356900.0 * math.cos(observer.latitude)
  return sinphi, cosphi


def _moon_topocentric(observer: AstroObserver, time: AstroTime) -> Equatorial:
  md = moon_celestial_data(time)
  eq = ecliptic_to_equatorial(md.latitude, md.longitude)
  parallax = moon_radius_vector_to_horizontal_parallax(md.radiusvector)
  sinphi, cosphi = _observer_rho(observer)
  hour = (time.sidereal_time(observer.longitude) - eq.rightascension + PI) % TWOPI - PI
  sin_pi = math.sin(parallax)
  denominator = math.cos(eq.declination) - cosphi * sin_pi * math.cos(hour)
  delta_ra = math.atan2(-cosphi * sin_pi * math.sin(hour), denominator)
  declination = math.atan2((math.sin(eq.declination) - sinphi * sin_pi) * math.cos(delta_ra), denominator)
  return Equatorial(declination, (eq.rightascension + delta_ra) % TWOPI)


def _event_samples(observer: AstroObserver, midnight: AstroTime, moon: bool) -> list[Equatorial]:
  samples = []
  for index in range(3):
    sample = midnight.add_seconds((index - 1) * SECS_IN_DAY)
    samples.append(_moon_topocentric(observer, sample) if moon else Equatorial(sun_declination(sample), sun_right_ascension(sample)))
  return samples


def _event_solver(observer: AstroObserver, time: AstroTime, altitude: float | None, direction: bool, moon: bool) -> AstroTime | None:
  midnight = time.trunc_to_day()
  samples = _event_samples(observer, midnight, moon)
  sidereal_midnight = midnight.sidereal_time(observer.longitude)
  middle = samples[1]
  if altitude is not None:
    horizon_zenith = HALFPI - altitude + observer.observeradjustment
    refraction = _refraction_at_zenith(horizon_zenith)
    effective = altitude - observer.observeradjustment - refraction
    ratio = (math.sin(effective) - math.sin(observer.latitude) * math.sin(middle.declination)) / (math.cos(observer.latitude) * math.cos(middle.declination))
    if abs(ratio) > 1.0:
      return None
    hour_angle = math.acos(max(-1.0, min(1.0, ratio)))
    target = hour_angle if direction else -hour_angle
  else:
    target = 0.0
  fraction = ((middle.rightascension + target - sidereal_midnight) % TWOPI) / TWOPI
  for _ in range(2):
    right = _interpolate_angle(fraction, samples[0].rightascension, samples[1].rightascension, samples[2].rightascension)
    sidereal = sidereal_midnight + TWOPI * 1.00273790935 * fraction
    hour_now = (sidereal - right + PI) % TWOPI - PI
    fraction += -hour_now / TWOPI if altitude is None else (target - hour_now) / TWOPI
  return _event_time(time, midnight, fraction)


def sun_transit_time(observer: AstroObserver, time: AstroTime, zenith: float, direction: bool) -> AstroTime | None:
  """Calculate a Sun rise, set or transit time for the day of ``time``.

  Args:
    observer (AstroObserver): Observer.
    time (AstroTime): A time on the day.
    zenith (float): Event zenith angle in radians; zero requests the culmination.
    direction (bool): ``False`` for rising and ``True`` for setting.

  Returns:
    AstroTime | None: Event time, or None when the event does not happen.
  """
  return _event_solver(observer, time, None if zenith == 0.0 else HALFPI - zenith, direction, False)


def moon_transit_time(observer: AstroObserver, time: AstroTime, zenith: float, direction: bool) -> AstroTime | None:
  """Calculate a Moon rise, set or transit time for the day of ``time``.

  Args:
    observer (AstroObserver): Observer.
    time (AstroTime): A time on the day.
    zenith (float): Event zenith angle in radians; zero requests the culmination.
    direction (bool): ``False`` for rising and ``True`` for setting.

  Returns:
    AstroTime | None: Event time, or None when the event does not happen.
  """
  return _event_solver(observer, time, None if zenith == 0.0 else HALFPI - zenith, direction, True)


def sun_transit_times(observer: AstroObserver, time: AstroTime, timedefs: dict[str, tuple[float, bool]]) -> dict[str, AstroTime | None]:
  """Calculate named Sun events from a table of zenith definitions.

  Args:
    observer (AstroObserver): Observer.
    time (AstroTime): A time on the day.
    timedefs (dict[str, tuple[float, bool]]): Event name to zenith in radians and direction.

  Returns:
    dict[str, AstroTime | None]: Event times, None for events that do not happen.
  """
  return {name: sun_transit_time(observer, time, zenith, direction) for name, (zenith, direction) in timedefs.items()}


def moon_rise_set_culm(observer: AstroObserver, time: AstroTime, resolution: int = 600) -> MoonTimes:
  """Calculate Moon rise, set and culmination by scanning the day.

  Args:
    observer (AstroObserver): Observer.
    time (AstroTime): A time on the day.
    resolution (int): Scan step in seconds.

  Returns:
    MoonTimes: Rise, set and culmination; unchanged midnight when the event does not occur.
  """
  check = time.trunc_to_day()
  rise = sett = culm = check
  max_altitude = -math.inf
  previous_visible = False
  for _ in range(math.ceil(SECS_IN_DAY / resolution)):
    coords = Ecliptic(moon_ecliptic_latitude(check), moon_ecliptic_longitude(check), 0.0)
    altitude = ecliptic_to_local(observer, check, coords.latitude, coords.longitude).altitude - 0.002321 + observer.observeradjustment
    visible = altitude > 0
    if visible != previous_visible:
      if visible:
        rise = check.add_seconds(-resolution / 2)
      else:
        sett = check.add_seconds(-resolution / 2)
      previous_visible = visible
    if altitude > max_altitude:
      max_altitude = altitude
      culm = check
    check = check.add_seconds(resolution)
  return MoonTimes(rise, sett, culm)


# -----------------------------------------------------------------------------
# MOON PHASES
# -----------------------------------------------------------------------------
def moon_age(time: AstroTime) -> float:
  """Return the lunar age in days.

  Args:
    time (AstroTime): Moment.

  Returns:
    float: Age in days in [0, 28).
  """
  delta = (time.jd - 2382148) ** 2 / (41048480 * SECS_IN_DAY)
  t = jd_to_jc(time.jd + delta)
  d = (5.198463 + 7771.377147 * t - 0.0000284489 * t**2 + t**3 / 9527.19) % TWOPI
  m = (6.240076 + 628.301955 * t) % TWOPI
  m1 = (2.355496 + 8328.691426 * t + 0.0001570273 * t**2 + t**3 / 1216.48) % TWOPI
  elong = d + 0.109764 * math.sin(m1) - 0.036765 * math.sin(m) + 0.022235 * math.sin(2 * d - m1) + 0.011484 * math.sin(2 * d) + 0.003735 * math.sin(2 * m1) + 0.001920 * math.sin(d)
  age = (elong + 0.112225) / TWOPI * 28
  return age - 28 if age >= 28 else age


_PHASE_LIMITS = (1.84566, 5.53699, 9.22831, 12.91963, 16.61096, 20.30228, 23.99361, 27.68493)


def moon_age_to_phase(age: float) -> int:
  """Map the lunar age in days to the index of the eight phases.

  Args:
    age (float): Age in days.

  Returns:
    int: Phase index 0 (new) to 7.
  """
  for index, limit in enumerate(_PHASE_LIMITS):
    if age < limit:
      return index
  return 0


def moon_phases(time: AstroTime) -> MoonPhase:
  """Return the current lunar age and phase index.

  Args:
    time (AstroTime): Moment.

  Returns:
    MoonPhase: Age in days and phase index.
  """
  age = moon_age(time)
  return MoonPhase(age, moon_age_to_phase(age))


_PHASE_ANGLES = (
  (5.231973, 0.001875, -0.0001600991),
  (4.396135, 0.000285, 0.0),
  (4.395263, 0.465163, 0.0),
  (6.098529, 0.635518, 0.0),
  (1.477596, 0.317759, 0.0),
  (2.473830, 0.930326, 0.0),
  (3.615275, 0.042826, 0.0),
  (2.702468, 0.127529, 0.0),
  (0.602488, 0.475798, 0.0),
  (3.616148, 0.002126, 0.0),
  (5.084842, 0.032190, 0.0),
  (2.822546, 0.422337, 0.0),
  (4.181111, 0.445288, 0.0),
  (5.786639, 0.062701, 0.0),
)
_PHASE_AMPLITUDES = (0.000325, 0.000165, 0.000164, 0.000126, 0.000110, 0.000062, 0.000060, 0.000056, 0.000047, 0.000042, 0.000040, 0.000037, 0.000035, 0.000023)


def moon_one_phase(time: AstroTime, phase: int) -> AstroTime:
  """Calculate the corrected time of a new, first quarter, full or last quarter moon.

  Args:
    time (AstroTime): Moment that selects the lunation.
    phase (int): 0 new moon, 2 first quarter, 4 full moon or 6 last quarter.

  Returns:
    AstroTime: Time of the phase in the zone of ``time``.

  Raises:
    ValueError: The phase is not 0, 2, 4 or 6.
  """
  if phase not in (0, 2, 4, 6):
    raise ValueError("moon phase must be 0, 2, 4 or 6")
  d = time.d
  k = math.floor(12.3685 * (d.year - 2000 + d.month / 12 + d.day / 365.25)) + phase / 8
  t = k / 1236.85
  t2, t3, t4 = t**2, t**3, t**4
  jde = 2451550.09766 + 29.530588861 * k + 0.00015437 * t2 - 0.000000150 * t3 + 0.00000000073 * t4
  e = 1 - 0.002516 * t - 0.0000074 * t2
  e2 = e**2
  m = (0.044565 + 0.507984 * k - 0.0000000244 * t2 - 0.0000000019 * t3) % TWOPI
  mdash = (3.517961 + 6.733776 * k + 0.0001877660 * t2 + 0.0000002161 * t3 - 0.000000001012 * t4) % TWOPI
  f = (2.804933 + 6.818487 * k - 0.0000281312 * t2 - 0.0000000396 * t3 + 0.000000000192 * t4) % TWOPI
  omega = (2.177728 - 0.027293 * k + 0.0000360794 * t2 + 0.0000000375 * t3) % TWOPI
  sin = math.sin
  cos = math.cos
  kfrac = round(k % 1, 4)
  if kfrac in (0.25, 0.75):
    correction = (
      -0.62801 * sin(mdash)
      + 0.17172 * e * sin(m)
      - 0.01183 * e * sin(mdash + m)
      + 0.00862 * sin(2 * mdash)
      + 0.00804 * sin(2 * f)
      + 0.00454 * e * sin(mdash - m)
      + 0.00204 * e2 * sin(2 * m)
      - 0.00180 * sin(mdash - 2 * f)
      - 0.00070 * sin(mdash + 2 * f)
      - 0.00040 * sin(3 * mdash)
      - 0.00034 * e * sin(2 * mdash - m)
      + 0.00032 * e * sin(m + 2 * f)
      + 0.00032 * e * sin(m - 2 * f)
      - 0.00028 * e2 * sin(mdash + 2 * m)
      + 0.00027 * e * sin(2 * mdash + m)
      - 0.00017 * sin(omega)
      - 0.00005 * sin(mdash - m - 2 * f)
      + 0.00004 * sin(2 * mdash + 2 * f)
      - 0.00004 * sin(mdash + m + 2 * f)
      + 0.00004 * sin(mdash - 2 * m)
      + 0.00003 * sin(mdash + m - 2 * f)
      + 0.00003 * sin(3 * m)
      + 0.00002 * sin(2 * mdash - 2 * f)
      + 0.00002 * sin(mdash - m + 2 * f)
      - 0.00002 * sin(3 * mdash + m)
    )
    w = 0.00306 - 0.00038 * e * cos(m) + 0.00026 * cos(mdash) - 0.00002 * cos(mdash - m) + 0.00002 * cos(mdash + m) + 0.00002 * cos(2 * f)
    correction += w if kfrac == 0.25 else -w
  else:
    a, b, c, dd, ee = (-0.40720, 0.17241, 0.01608, 0.01039, 0.00739) if kfrac == 0 else (-0.40614, 0.17302, 0.01614, 0.01043, 0.00734)
    ff = 0.00208 if kfrac == 0 else 0.00209
    correction = (
      a * sin(mdash)
      + b * e * sin(m)
      + c * sin(2 * mdash)
      + dd * sin(2 * f)
      + ee * e * sin(mdash - m)
      - 0.00514 * e * sin(mdash + m)
      + ff * e2 * sin(2 * m)
      - 0.00111 * sin(mdash - 2 * f)
      - 0.00057 * sin(mdash + 2 * f)
      + 0.00056 * e * sin(2 * mdash + m)
      - 0.00042 * sin(3 * mdash)
      + 0.00042 * e * sin(m + 2 * f)
      + 0.00038 * e * sin(m - 2 * f)
      - 0.00024 * e * sin(2 * mdash - m)
      - 0.00017 * sin(omega)
      - 0.00007 * sin(mdash + 2 * m)
      + 0.00004 * sin(2 * mdash - 2 * f)
      + 0.00004 * sin(3 * m)
    )
  angles = [(c0 + c1 * k + c2 * t2) % TWOPI for c0, c1, c2 in _PHASE_ANGLES]
  correction += sum(amp * sin(angle) for amp, angle in zip(_PHASE_AMPLITUDES, angles, strict=True))
  return AstroTime.create((jde + correction - 2440587.5) * SECS_IN_DAY, time.tz)
