"""Core: constants, time and observer types, coordinate types and unit conversions of the almanac library.

Public API:

  - ``Ecliptic``: ecliptic coordinates (a ``NamedTuple``):

    - ``to_equatorial()``: convert the latitude and longitude to equatorial coordinates
    - ``seen_from(earth, observer, time)``: convert heliocentric coordinates to geocentric and local data
  - ``Equatorial``: equatorial coordinates (a ``NamedTuple``):

    - ``to_local(observer, time)``: convert to local altitude and azimuth in radians
  - ``AstroObserver``: geographic position and horizon obstruction of an observer:

    - ``create(latitude, longitude, elevation=0.0, obscuring_distance=0.0, obscuring_height=0.0)``: create an observer
    - ``rho``: geocentric ``(rho * sin(phi'), rho * cos(phi'))`` of the observer, used for the parallax correction
    - ``refraction_at_zenith(zenith)``: the atmospheric refraction in radians at a zenith angle in radians
  - ``AstroTime``: an astronomical time:

    - ``create(value=None, tz=UTC)``: create a time from a ``datetime`` or a number
    - ``tz``: time zone of the local representation
    - ``add_seconds(seconds)``: a time shifted by an elapsed number of seconds
    - ``trunc_to_day()``: midnight of the local calendar date
    - ``sidereal_time(longitude)``: the local sidereal time
  - ``jd_to_jc(value)``: convert Julian days to Julian centuries.

Behavior:

  - Angles are expressed in radians unless a name or field says otherwise.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import NamedTuple

# OWN MODULES
from core.utils import clamp

# =============================================================================
# GLOBALS
# =============================================================================
PI = math.pi
HALFPI = math.pi / 2
TWOPI = 2 * math.pi
SECS_IN_DAY = 86400.0
J2000 = 2451545.0
EARTH_OBLIQUITY = 0.409035
PLANETS = ("earth", "mercury", "venus", "mars", "jupiter", "saturn", "uranus", "neptunus", "pluto")


# =============================================================================
# CLASSES
# =============================================================================
# -----------------------------------------------------------------------------
# COORDINATES AND RESULT TYPES
# -----------------------------------------------------------------------------
class Ecliptic(NamedTuple):
  """Ecliptic coordinates in radians with the radius vector in astronomical units (kilometers for the Moon)."""

  latitude: float
  longitude: float
  radiusvector: float

  def to_equatorial(self) -> Equatorial:
    """Convert the latitude and longitude to equatorial coordinates.

    Returns:
      Equatorial: Declination and right ascension in radians.
    """
    sin_e, cos_e = math.sin(EARTH_OBLIQUITY), math.cos(EARTH_OBLIQUITY)
    declination = math.asin(math.sin(self.latitude) * cos_e + math.cos(self.latitude) * sin_e * math.sin(self.longitude))
    rightascension = math.atan2(math.sin(self.longitude) * cos_e - math.tan(self.latitude) * sin_e, math.cos(self.longitude))
    return Equatorial(declination, rightascension)

  def seen_from(self, earth: Ecliptic, observer: AstroObserver, time: AstroTime) -> tuple[float, float, float]:
    """Convert heliocentric coordinates to geocentric and local data.

    Args:
      earth: Heliocentric coordinates of the Earth at ``time``.
      observer: Observer.
      time: Moment.

    Returns:
      tuple[float, float, float]: Distance in astronomical units, altitude and azimuth in radians.
    """
    x = self.radiusvector * math.cos(self.latitude) * math.cos(self.longitude) - earth.radiusvector * math.cos(earth.latitude) * math.cos(earth.longitude)
    y = self.radiusvector * math.cos(self.latitude) * math.sin(self.longitude) - earth.radiusvector * math.cos(earth.latitude) * math.sin(earth.longitude)
    z = self.radiusvector * math.sin(self.latitude) - earth.radiusvector * math.sin(earth.latitude)
    altitude, azimuth = Ecliptic(math.atan2(z, math.hypot(x, y)), math.atan2(y, x), 0.0).to_equatorial().to_local(observer, time)
    return math.sqrt(x * x + y * y + z * z), altitude, azimuth


class Equatorial(NamedTuple):
  """Equatorial coordinates in radians."""

  declination: float
  rightascension: float

  def to_local(self, observer: AstroObserver, time: AstroTime) -> tuple[float, float]:
    """Convert to local altitude and azimuth in radians.

    Args:
      observer: Observer.
      time: Moment of observation.

    Returns:
      tuple[float, float]: Altitude and azimuth.
    """
    phi = observer.latitude
    hour = time.sidereal_time(observer.longitude) - self.rightascension
    altitude = math.asin(math.sin(phi) * math.sin(self.declination) + math.cos(phi) * math.cos(self.declination) * math.cos(hour))
    azimuth = math.atan2(math.sin(hour), math.cos(hour) * math.sin(phi) - math.tan(self.declination) * math.cos(phi)) + PI
    return altitude, azimuth


# -----------------------------------------------------------------------------
# OBSERVER AND TIME
# -----------------------------------------------------------------------------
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
      latitude: Latitude in degrees, clamped to [-89.8, 89.8].
      longitude: Longitude in degrees.
      elevation: Elevation above sea level in meters.
      obscuring_distance: Distance to a horizon obstruction in meters.
      obscuring_height: Obstruction height in meters.

    Returns:
      AstroObserver: Observer with degree and radian coordinates.
    """
    lat = clamp(latitude, -89.8, 89.8)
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

  @property
  def rho(self) -> tuple[float, float]:
    """Return the geocentric observer terms used for the parallax correction.

    Returns:
      tuple[float, float]: ``rho * sin(phi')`` and ``rho * cos(phi')``.
    """
    flattening = 0.99664719
    u = math.atan(flattening * math.tan(self.latitude))
    sinphi = flattening * math.sin(u) + self.elevation / 6356900.0 * math.sin(self.latitude)
    cosphi = math.cos(u) + self.elevation / 6356900.0 * math.cos(self.latitude)
    return sinphi, cosphi

  @staticmethod
  def refraction_at_zenith(zenith: float) -> float:
    """Return the atmospheric refraction at a zenith angle.

    Args:
      zenith: Zenith angle in radians.

    Returns:
      float: Refraction in radians.
    """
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
      value: ``None`` for now, an aware datetime, a naive local datetime in ``tz`` or a Unix timestamp.
      tz: Time zone of the local representation.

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
    """Return the time zone of the local representation.

    Returns:
      tzinfo: The zone of ``d``, or UTC when ``d`` has none.
    """
    return self.d.tzinfo or UTC

  def add_seconds(self, seconds: float) -> AstroTime:
    """Return a time shifted by an elapsed number of seconds.

    Args:
      seconds: Seconds to add, resolved to milliseconds.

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
      longitude: Observer longitude in radians.

    Returns:
      float: Sidereal time in radians.
    """
    return (self.gmst0 + longitude) % TWOPI


# =============================================================================
# FUNCTIONS
# =============================================================================
# -----------------------------------------------------------------------------
# TIME SCALE CONVERSIONS
# -----------------------------------------------------------------------------
def jd_to_jc(value: float) -> float:
  """Convert a Julian date to Julian centuries from J2000.0.

  Args:
    value: Julian date.

  Returns:
    float: Julian centuries.
  """
  return (value - J2000) / 36525.0
