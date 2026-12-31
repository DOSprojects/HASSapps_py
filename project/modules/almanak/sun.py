"""Sun: position, apparent coordinates and equation of time.

Public API:

  - ``Sun``: a ``Luminary``:

    - ``ecliptic()``: the geocentric ecliptic coordinates, derived from the Earth
    - ``seen_from(observer)``: equatorial and local data
    - ``declination()``: the apparent declination in radians
    - ``right_ascension()``: the apparent right ascension in radians
    - ``equatorial(observer)``: the apparent equatorial position; the parallax is ignored for the Sun
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math

# OWN MODULES
from .core import EARTH_OBLIQUITY, PI, TWOPI, AstroObserver, Ecliptic, Equatorial
from .luminary import Luminary


# =============================================================================
# CLASSES
# =============================================================================
# -----------------------------------------------------------------------------
# SUN
# -----------------------------------------------------------------------------
class Sun(Luminary):
  """The Sun at one moment, computed from the Earth's orbit.

  Attributes:
    time (AstroTime): Moment.
    earth (Earth): Earth at the same moment.
  """

  @property
  def ecliptic(self) -> Ecliptic:
    """Return the geocentric ecliptic coordinates, derived from the Earth.

    Returns:
      Ecliptic: Geocentric ecliptic coordinates.
    """
    earth = self.earth.ecliptic
    return Ecliptic(-earth.latitude, (earth.longitude + PI) % TWOPI, earth.radiusvector)

  def seen_from(self, observer: AstroObserver) -> tuple[float, float, float]:
    """Calculate equatorial and local data.

    Args:
      observer: Observer.

    Returns:
      tuple[float, float, float]: Distance in astronomical units, altitude and azimuth in radians.
    """
    return self.ecliptic.seen_from(self.earth.ecliptic, observer, self.time)

  @property
  def _apparent_longitude(self) -> float:
    """Mean longitude of the Sun in radians, corrected for nutation and aberration."""
    century = self.time.t
    omega = math.radians(125.04 - 1934.136 * century)
    l0 = math.radians(280.46646 + century * (36000.76983 + century * 0.0003032))
    return l0 - math.radians(0.00569) - math.radians(0.00478) * math.sin(omega)

  @property
  def declination(self) -> float:
    """Return the apparent declination.

    Returns:
      float: Declination in radians.
    """
    return math.asin(math.sin(EARTH_OBLIQUITY) * math.sin(self._apparent_longitude))

  @property
  def right_ascension(self) -> float:
    """Return the apparent right ascension.

    Returns:
      float: Right ascension in radians.
    """
    lam = self._apparent_longitude
    return math.atan2(math.cos(EARTH_OBLIQUITY) * math.sin(lam), math.cos(lam))

  def equatorial(self, observer: AstroObserver) -> Equatorial:
    """Return the apparent equatorial position; parallax is ignored for the Sun.

    Args:
      observer: Observer; unused.

    Returns:
      Equatorial: Declination and right ascension in radians.
    """
    return Equatorial(self.declination, self.right_ascension)
