"""Planet: planet positions from the VSOP87 series and the Pluto series.

Public API:

  - ``Planet``:

    - ``latitude()``: the ecliptic latitude in radians
    - ``longitude()``: the normalized ecliptic longitude in radians, in [0, 2π)
    - ``radius()``: the distance to the Sun in astronomical units
    - ``ecliptic()``: the heliocentric latitude, longitude and radius vector
    - ``seen_from(observer, earth)``: geocentric, equatorial and local data
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from functools import cached_property

# OWN MODULES
from .core import PLANETS, TWOPI, AstroObserver, AstroTime, Ecliptic
from .data import PLUTO_ARG, PLUTO_LAT, PLUTO_LON, PLUTO_RAD, VSOP87


# =============================================================================
# CLASSES
# =============================================================================
# -----------------------------------------------------------------------------
# PLANETS
# -----------------------------------------------------------------------------
class Planet:
  """Heliocentric position of a planet at one moment.

  Values are computed on first use and cached, so a planet object is meant for a single moment.

  Attributes:
    name (str): Lowercase planet name, see ``PLANETS``.
    time (AstroTime): Moment.
  """

  _MAX_ORDER = {"L": 5, "B": 4, "R": 5}

  def __init__(self, name: str, time: AstroTime) -> None:
    """Create a planet at a moment.

    Args:
      name: Lowercase planet name, see ``PLANETS``.
      time: Moment.

    Raises:
      ValueError: The planet name is unknown.
    """
    if name not in PLANETS:
      raise ValueError(f"unknown planet: {name}")
    self.name = name
    self.time = time

  def _series(self, component: str) -> float:
    """Sum the VSOP87 series of component ``L``, ``B`` or ``R``."""
    time = self.time
    tables = VSOP87[self.name][component]
    rho_powers = (1.0, time.rho, time.rho_2, time.rho_3, time.rho_4, time.rho_5)
    total = 0.0
    for order in range(min(self._MAX_ORDER[component], len(tables) - 1) + 1):
      total += sum(a * math.cos(b + c * time.rho) for a, b, c in tables[order]) * rho_powers[order]
    return total / 100000000.0

  @property
  def _pluto_angles(self) -> tuple[float, float, float]:
    """Mean angles J, S and P of Jupiter, Saturn and Pluto in radians."""
    t = self.time.t
    return 0.599521 + 52.96909695 * t, 0.874061 + 21.32990964 * t, 4.170639 + 2.53002928 * t

  @staticmethod
  def _pluto_sum(coefficients: tuple[tuple[float, ...], ...], j: float, s: float, p: float, degrees: bool) -> float:
    """Sum the periodic Pluto terms for the angles ``j``, ``s`` and ``p``; ``degrees`` tells whether they are in degrees."""
    total = 0.0
    for (aj, as_, ap), (sin_c, cos_c) in zip(PLUTO_ARG, coefficients, strict=True):
      alpha = aj * j + as_ * s + ap * p
      if degrees:
        alpha = math.radians(alpha)
      total += sin_c * math.sin(alpha) + cos_c * math.cos(alpha)
    return total

  @cached_property
  def latitude(self) -> float:
    """Return the ecliptic latitude.

    Returns:
      float: Ecliptic latitude in radians.
    """
    if self.name == "pluto":
      return math.radians(self._pluto_sum(PLUTO_LAT, *self._pluto_angles, degrees=False) / 1000000.0 - 3.908239)
    return self._series("B")

  @cached_property
  def longitude(self) -> float:
    """Return the normalized ecliptic longitude.

    Returns:
      float: Ecliptic longitude in radians, in [0, 2π).
    """
    if self.name == "pluto":
      total = self._pluto_sum(PLUTO_LON, *self._pluto_angles, degrees=False)
      return math.radians(total / 1000000.0 + (238.958116 + 144.96 * self.time.t)) % TWOPI
    return self._series("L") % TWOPI

  @cached_property
  def radius(self) -> float:
    """Return the distance to the Sun.

    Returns:
      float: Distance in astronomical units.
    """
    if self.name == "pluto":
      t = self.time.t
      j, s, p = 34.35 + 3034.9057 * t, 50.08 + 1222.1138 * t, 238.96 + 144.9600 * t
      return self._pluto_sum(PLUTO_RAD, j, s, p, degrees=True) / 10000000.0 + 40.7241346
    return self._series("R")

  @property
  def ecliptic(self) -> Ecliptic:
    """Return the heliocentric position.

    Returns:
      Ecliptic: Heliocentric latitude, longitude and radius vector.
    """
    return Ecliptic(self.latitude, self.longitude, self.radius)

  def seen_from(self, observer: AstroObserver, earth: Planet) -> tuple[float, float, float]:
    """Calculate geocentric, equatorial and local data.

    Args:
      observer: Observer.
      earth: Earth at the same moment.

    Returns:
      tuple[float, float, float]: Distance in astronomical units, altitude and azimuth in radians.
    """
    return self.ecliptic.seen_from(earth.ecliptic, observer, self.time)
