"""Moon: position, rise, set, culmination, age and phases.

Public API:

  - ``Moon``: a ``Luminary``:

    - ``mean_longitude()``, ``mean_elongation()``, ``mean_anomaly()``, ``argument_of_latitude()``: the mean arguments in radians
    - ``latitude()``, ``longitude()``: the ecliptic latitude and the normalized ecliptic longitude in radians
    - ``radius()``: the geocentric distance in kilometers
    - ``horizontal_parallax()``: the horizontal parallax in radians
    - ``seen_from(observer)``: equatorial and local data
    - ``equatorial(observer)``: the topocentric equatorial position, corrected for the parallax of ``observer``
    - ``rise_set_culm(observer, time, resolution=600)``: rise, set and culmination, found by scanning the day
    - ``age()``: the lunar age in days, in [0, 28)
    - ``phase()``: the lunar age in days and the index of the eight phases, 0 (new) to 7
    - ``phase_time(phase)``: the corrected time of a new, first quarter, full or last quarter moon
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from functools import cached_property

# OWN MODULES
from .core import PI, SECS_IN_DAY, TWOPI, AstroObserver, AstroTime, Ecliptic, Equatorial, jd_to_jc
from .data import MOON_ARGS_LAT, MOON_ARGS_LON, MOON_COEFF_LAT, MOON_COEFF_LON
from .luminary import Luminary


# =============================================================================
# CLASSES
# =============================================================================
# -----------------------------------------------------------------------------
# MOON
# -----------------------------------------------------------------------------
class Moon(Luminary):
  """The Moon at one moment, with position, age and phases.

  Attributes:
    time (AstroTime): Moment.
    earth (Earth): Earth at the same moment.
  """

  _PHASE_LIMITS = (1.84566, 5.53699, 9.22831, 12.91963, 16.61096, 20.30228, 23.99361, 27.68493)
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

  @property
  def mean_longitude(self) -> float:
    """Return the mean longitude.

    Returns:
      float: Mean longitude in radians.
    """
    t = self.time
    return (3.810340 + 8399.709112 * t.t - 0.0000275518 * t.t_2 + t.t_3 / 9404.5 - t.t_3 / 1137849.9) % TWOPI

  @property
  def mean_elongation(self) -> float:
    """Return the mean elongation from the Sun.

    Returns:
      float: Mean elongation in radians.
    """
    t = self.time
    return (5.198467 + 7771.377145 * t.t - 0.0000328454 * t.t_2 + t.t_3 / 9527.2 - t.t_4 / 1973356.5) % TWOPI

  @property
  def mean_anomaly(self) -> float:
    """Return the mean anomaly.

    Returns:
      float: Mean anomaly in radians.
    """
    t = self.time
    return (2.355556 + 8328.691425 * t.t + 0.0001525662 * t.t_2 + t.t_3 / 1216.5 - t.t_4 / 256772.8) % TWOPI

  @property
  def argument_of_latitude(self) -> float:
    """Return the argument of latitude.

    Returns:
      float: Argument of latitude in radians.
    """
    t = self.time
    return (1.627905 + 8433.466158 * t.t - 0.0000637726 * t.t_2 - t.t_3 / 61540.3 + t.t_4 / 15067602.0) % TWOPI

  @cached_property
  def latitude(self) -> float:
    """Return the ecliptic latitude.

    Returns:
      float: Ecliptic latitude in radians.
    """
    ldash, d, m = self.mean_longitude, self.mean_elongation, self.earth.mean_anomaly
    mdash, f, e = self.mean_anomaly, self.argument_of_latitude, self.earth.eccentricity_factor
    a1 = (119.75 + 131.849 * self.time.t) % TWOPI
    a3 = (313.45 + 481266.484 * self.time.t) % TWOPI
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

  @cached_property
  def longitude(self) -> float:
    """Return the normalized ecliptic longitude.

    Returns:
      float: Ecliptic longitude in radians.
    """
    ldash, d, m = self.mean_longitude, self.mean_elongation, self.earth.mean_anomaly
    mdash, f, e = self.mean_anomaly, self.argument_of_latitude, self.earth.eccentricity_factor
    a1 = (2.090032 + 2.301199 * self.time.t) % TWOPI
    a2 = (0.926595 + 8364.739848 * self.time.t) % TWOPI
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

  @cached_property
  def radius(self) -> float:
    """Return the geocentric distance.

    Returns:
      float: Distance in kilometers.
    """
    d, m, mdash = self.mean_elongation, self.earth.mean_anomaly, self.mean_anomaly
    f, e = self.argument_of_latitude, self.earth.eccentricity_factor
    sigma = 0.0
    for (kd, km, kmdash, kf), (_, cos_c) in zip(MOON_ARGS_LON, MOON_COEFF_LON, strict=True):
      term = cos_c * math.cos(kd * d + km * m + kmdash * mdash + kf * f)
      if km != 0:
        term *= e
      sigma += term
    return 385000.56 + sigma / 1000

  @property
  def horizontal_parallax(self) -> float:
    """Return the horizontal parallax.

    Returns:
      float: Horizontal parallax in radians.
    """
    return math.asin(6378.14 / self.radius)

  def seen_from(self, observer: AstroObserver) -> tuple[float, float, float]:
    """Calculate equatorial and local data.

    Args:
      observer: Observer.

    Returns:
      tuple[float, float, float]: Distance in kilometers, altitude and azimuth in radians.
    """
    eq = Ecliptic(self.latitude, self.longitude, 0.0).to_equatorial()
    altitude, azimuth = eq.to_local(observer, self.time)
    return self.radius, altitude, azimuth

  def equatorial(self, observer: AstroObserver) -> Equatorial:
    """Return the topocentric equatorial position, corrected for the parallax of ``observer``.

    Args:
      observer: Observer.

    Returns:
      Equatorial: Declination and right ascension in radians.
    """
    eq = Ecliptic(self.latitude, self.longitude, 0.0).to_equatorial()
    sinphi, cosphi = observer.rho
    hour = (self.time.sidereal_time(observer.longitude) - eq.rightascension + PI) % TWOPI - PI
    sin_pi = math.sin(self.horizontal_parallax)
    denominator = math.cos(eq.declination) - cosphi * sin_pi * math.cos(hour)
    delta_ra = math.atan2(-cosphi * sin_pi * math.sin(hour), denominator)
    declination = math.atan2((math.sin(eq.declination) - sinphi * sin_pi) * math.cos(delta_ra), denominator)
    return Equatorial(declination, (eq.rightascension + delta_ra) % TWOPI)

  # ---------------------------------------------------------------------------
  # Rise, set and culmination
  # ---------------------------------------------------------------------------
  @classmethod
  def rise_set_culm(cls, observer: AstroObserver, time: AstroTime, resolution: int = 600) -> tuple[AstroTime, AstroTime, AstroTime]:
    """Calculate rise, set and culmination by scanning the day.

    Args:
      observer: Observer.
      time: A time on the day.
      resolution: Scan step in seconds.

    Returns:
      tuple[AstroTime, AstroTime, AstroTime]: Rise, set and culmination; unchanged midnight when the event does not occur.
    """
    check = time.trunc_to_day()
    rise = sett = culm = check
    max_altitude = -math.inf
    previous_visible = False
    for _ in range(math.ceil(SECS_IN_DAY / resolution)):
      moon = cls(check)
      altitude = Ecliptic(moon.latitude, moon.longitude, 0.0).to_equatorial().to_local(observer, check)[0] - 0.002321 + observer.observeradjustment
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
    return rise, sett, culm

  # ---------------------------------------------------------------------------
  # Age and phases
  # ---------------------------------------------------------------------------
  @property
  def age(self) -> float:
    """Return the lunar age.

    Returns:
      float: Age in days, in [0, 28).
    """
    time = self.time
    delta = (time.jd - 2382148) ** 2 / (41048480 * SECS_IN_DAY)
    t = jd_to_jc(time.jd + delta)
    d = (5.198463 + 7771.377147 * t - 0.0000284489 * t**2 + t**3 / 9527.19) % TWOPI
    m = (6.240076 + 628.301955 * t) % TWOPI
    m1 = (2.355496 + 8328.691426 * t + 0.0001570273 * t**2 + t**3 / 1216.48) % TWOPI
    elong = d + 0.109764 * math.sin(m1) - 0.036765 * math.sin(m) + 0.022235 * math.sin(2 * d - m1) + 0.011484 * math.sin(2 * d) + 0.003735 * math.sin(2 * m1) + 0.001920 * math.sin(d)
    age = (elong + 0.112225) / TWOPI * 28
    return age - 28 if age >= 28 else age

  @property
  def phase(self) -> tuple[float, int]:
    """Return the lunar age and phase index.

    Returns:
      tuple[float, int]: Age in days and the index of the eight phases, 0 (new) to 7.
    """
    age = self.age
    for index, limit in enumerate(self._PHASE_LIMITS):
      if age < limit:
        return age, index
    return age, 0

  def phase_time(self, phase: int) -> AstroTime:
    """Calculate the corrected time of a new, first quarter, full or last quarter moon.

    Args:
      phase: 0 new moon, 2 first quarter, 4 full moon or 6 last quarter.

    Returns:
      AstroTime: Time of the phase in the zone of this moment; the lunation is selected by this moment.

    Raises:
      ValueError: The phase is not 0, 2, 4 or 6.
    """
    if phase not in (0, 2, 4, 6):
      raise ValueError("moon phase must be 0, 2, 4 or 6")
    time = self.time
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
    angles = [(c0 + c1 * k + c2 * t2) % TWOPI for c0, c1, c2 in self._PHASE_ANGLES]
    correction += sum(amp * sin(angle) for amp, angle in zip(self._PHASE_AMPLITUDES, angles, strict=True))
    return AstroTime.create((jde + correction - 2440587.5) * SECS_IN_DAY, time.tz)
