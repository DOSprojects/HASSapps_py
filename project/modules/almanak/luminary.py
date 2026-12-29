"""Luminary: shared base of the Sun and Moon with rise, set and transit solving.

Public API:

  - ``Luminary``: the base class:

    - ``equatorial(observer)``: the equatorial position as seen by ``observer``
    - ``transit_time(observer, time, zenith, direction)``: a rise, set or transit time for the day of ``time``; None when there is none
    - ``transit_times(observer, time, timedefs)``: named events from a table of zenith definitions
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math

# OWN MODULES
from core.utils import clamp

from .core import HALFPI, PI, SECS_IN_DAY, TWOPI, AstroObserver, AstroTime, Equatorial
from .earth import Earth


# =============================================================================
# CLASSES
# =============================================================================
class Luminary:
  """Base of the Sun and Moon: a body at one moment with rise, set and transit solving.

  Attributes:
    time (AstroTime): Moment.
    earth (Earth): The Earth at the same moment.
  """

  def __init__(self, time: AstroTime) -> None:
    """Create the body at a moment.

    Args:
      time (AstroTime): Moment.
    """
    self.time = time
    self.earth = Earth(time)

  def equatorial(self, observer: AstroObserver) -> Equatorial:
    """Return the equatorial position as seen by ``observer``.

    Args:
      observer (AstroObserver): Observer.

    Returns:
      Equatorial: Declination and right ascension in radians.

    Raises:
      NotImplementedError: Always; subclasses must override it.
    """
    raise NotImplementedError

  # ---------------------------------------------------------------------------
  # Rise, set and transit
  # ---------------------------------------------------------------------------
  @classmethod
  def transit_time(cls, observer: AstroObserver, time: AstroTime, zenith: float, direction: bool) -> AstroTime | None:
    """Calculate a rise, set or transit time for the day of ``time``.

    Args:
      observer (AstroObserver): Observer.
      time (AstroTime): A time on the day.
      zenith (float): Event zenith angle in radians; zero requests the culmination.
      direction (bool): ``False`` for rising and ``True`` for setting.

    Returns:
      AstroTime | None: Event time, or None when the event does not happen.
    """
    altitude = None if zenith == 0.0 else HALFPI - zenith
    midnight = time.trunc_to_day()
    samples = [cls(midnight.add_seconds((index - 1) * SECS_IN_DAY)).equatorial(observer) for index in range(3)]
    sidereal_midnight = midnight.sidereal_time(observer.longitude)
    middle = samples[1]
    if altitude is not None:
      horizon_zenith = HALFPI - altitude + observer.observeradjustment
      refraction = AstroObserver.refraction_at_zenith(horizon_zenith)
      effective = altitude - observer.observeradjustment - refraction
      ratio = (math.sin(effective) - math.sin(observer.latitude) * math.sin(middle.declination)) / (math.cos(observer.latitude) * math.cos(middle.declination))
      if abs(ratio) > 1.0:
        return None
      hour_angle = math.acos(clamp(ratio, -1.0, 1.0))
      target = hour_angle if direction else -hour_angle
    else:
      target = 0.0
    fraction = ((middle.rightascension + target - sidereal_midnight) % TWOPI) / TWOPI
    for _ in range(2):
      right = cls._interpolate_angle(fraction, samples[0].rightascension, samples[1].rightascension, samples[2].rightascension)
      sidereal = sidereal_midnight + TWOPI * 1.00273790935 * fraction
      hour_now = (sidereal - right + PI) % TWOPI - PI
      fraction += -hour_now / TWOPI if altitude is None else (target - hour_now) / TWOPI
    return midnight.add_seconds(fraction * SECS_IN_DAY)

  @staticmethod
  def _interpolate_angle(n: float, previous: float, current: float, following: float) -> float:
    """Interpolate an angle at fraction ``n`` between three samples, handling the wrap at 2π."""
    first = (current - previous + PI) % TWOPI - PI
    second = (following - current + PI) % TWOPI - PI
    return current + n * (first + second + n * (second - first)) / 2

  @classmethod
  def transit_times(cls, observer: AstroObserver, time: AstroTime, timedefs: dict[str, tuple[float, bool]]) -> dict[str, AstroTime | None]:
    """Calculate named events from a table of zenith definitions.

    Args:
      observer (AstroObserver): Observer.
      time (AstroTime): A time on the day.
      timedefs (dict[str, tuple[float, bool]]): Event name to zenith in radians and direction.

    Returns:
      dict[str, AstroTime | None]: Event times, None for events that do not happen.
    """
    return {name: cls.transit_time(observer, time, zenith, direction) for name, (zenith, direction) in timedefs.items()}
