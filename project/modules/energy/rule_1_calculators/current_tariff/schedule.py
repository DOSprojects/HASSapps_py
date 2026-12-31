"""Schedule: time-of-use tariff schedule.

Public API:

  - ``Tariff``: the tariff in force at one moment: its name, whether it is a low tariff, and the import and export price per kWh.
  - ``Period``: a tariff valid on some days between two times of day:

    - ``matches(moment)``: whether the moment falls in the period; a period past midnight also covers the early hours of the next day
  - ``Version``: a schedule valid from a date: a default tariff and the periods that override it.
  - ``TariffSchedule``: the tariff lookup over one or more dated versions:

    - ``from_config(config)``: build a schedule from configuration
    - ``at(moment)``: the tariff in force at a local time: the first matching period, else the default of the version in force, None before the first version

Settings:

  - A schedule is configured as a default tariff plus periods::

      {"default": {"name": "normal", "import": 0.32, "export": 0.04},
       "periods": [{"name": "night", "days": "all", "start": "22:00", "end": "06:00", "low": True, "import": 0.21, "export": 0.04}]}

  - ``days``: ``all``, ``weekdays``, ``weekend``, a day name (``mon`` to ``sun``) or a list of them.
  - Prices are optional and stay None when not configured.
  - ``versions``: tariff changes over time, each a schedule with a ``from`` date (``YYYY-MM-DD``).

Behavior:

  - The first period that matches wins and the default applies outside all periods.
  - A period that ends before it starts runs past midnight and belongs to the day it starts on.
  - The latest version that has started applies, and times before the first version have no tariff.
  - The schedule is a pure function of the time and does not read Home Assistant.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any

from core.utils import is_number

# =============================================================================
# GLOBALS
# =============================================================================
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_GROUPS = {"all": range(7), "weekdays": range(5), "weekend": range(5, 7)}


# =============================================================================
# TARIFF DATA CLASSES
# =============================================================================
@dataclass(frozen=True)
class Tariff:
  """Tariff in force at one moment.

  Attributes:
    name: Display name of the tariff.
    low: Whether this tariff is the low-rate period.
    import_price: Price per kWh imported from the grid, or ``None``.
    export_price: Price per kWh exported to the grid, or ``None``.
  """

  name: str
  low: bool = False
  import_price: float | None = None
  export_price: float | None = None


@dataclass(frozen=True)
class Period:
  """Tariff valid on some days between two times of day.

  Attributes:
    tariff: Tariff applying during this period.
    days: Weekday numbers on which this period starts.
    start: Inclusive local time at which the period starts.
    end: Exclusive local time at which the period ends.
  """

  tariff: Tariff
  days: frozenset[int]
  start: time
  end: time

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def matches(self, moment: datetime) -> bool:
    """Tell whether the moment falls in the period; a period past midnight also covers the early hours of the next day.

    Args:
      moment: Local date and time to evaluate.

    Returns:
      bool: True when the moment is inside this period.
    """
    now, weekday = moment.time(), moment.weekday()
    if self.start < self.end:
      return weekday in self.days and self.start <= now < self.end
    if self.start == self.end:
      return False
    return (weekday in self.days and now >= self.start) or ((weekday - 1) % 7 in self.days and now < self.end)


@dataclass(frozen=True)
class Version:
  """Schedule valid from a date: a default tariff and the periods that override it.

  Attributes:
    start: Date from which this version applies.
    default: Tariff used outside matching periods.
    periods: Ordered periods overriding the default tariff.
  """

  start: date
  default: Tariff
  periods: tuple[Period, ...]


# =============================================================================
# TARIFF SCHEDULE CLASS
# =============================================================================
class TariffSchedule:
  """Tariff lookup over one or more dated versions.

  Attributes:
    _versions: Ordered schedule versions, earliest first.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, versions: list[Version]) -> None:
    """Store the versions ordered by start date.

    Args:
      versions: Schedule versions; they are copied and sorted by start date.
    """
    self._versions = sorted(versions, key=lambda version: version.start)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def from_config(cls, config: Mapping[str, Any]) -> TariffSchedule:
    """Build a schedule from configuration.

    Args:
      config: A schedule, or ``{"versions": [...]}`` of schedules with a ``from`` date.

    Returns:
      The schedule.

    Raises:
      ValueError: The configuration is invalid; the message lists every problem.
    """
    problems: list[str] = []
    if "versions" in config:
      raw_versions = config["versions"] if isinstance(config["versions"], list) else []
      if not raw_versions:
        problems.append("versions: must be a non-empty list")
      entries = [(f"versions[{index}]", raw) for index, raw in enumerate(raw_versions)]
    else:
      entries = [("tariff", {"from": "0001-01-01", **config})]
    versions = [version for where, raw in entries if (version := _version(where, raw, problems)) is not None]
    if problems:
      raise ValueError("Invalid tariff: " + "; ".join(problems))
    return cls(versions)

  def at(self, moment: datetime) -> Tariff | None:
    """Return the tariff in force at a local time: the first matching period, else the default of the version in force, None before the first version.

    Args:
      moment: Local date and time for which the tariff is requested.

    Returns:
      Tariff | None: The tariff in force, or None before the first version.
    """
    version = next((item for item in reversed(self._versions) if item.start <= moment.date()), None)
    if version is None:
      return None
    return next((period.tariff for period in version.periods if period.matches(moment)), version.default)


# =============================================================================
# PARSING HELPERS
# =============================================================================
def _version(where: str, raw: Any, problems: list[str]) -> Version | None:
  """Parse one schedule, appending every problem to ``problems``; None when it has any.

  Args:
    where: Configuration path used in validation messages.
    raw: Untrusted configuration mapping being parsed.
    problems: List receiving validation messages.

  Returns:
    Parsed value, or ``None`` when validation fails.
  """
  if not isinstance(raw, Mapping):
    problems.append(f"{where}: must be a mapping")
    return None
  count = len(problems)
  try:
    start = date.fromisoformat(str(raw.get("from")))
  except ValueError:
    problems.append(f"{where}.from: not a date YYYY-MM-DD")
    start = date.min
  default = _tariff(f"{where}.default", raw.get("default") or {}, problems)
  raw_periods = raw.get("periods") or []
  if not isinstance(raw_periods, list):
    problems.append(f"{where}.periods: must be a list")
    raw_periods = []
  periods = [period for index, item in enumerate(raw_periods) if (period := _period(f"{where}.periods[{index}]", item, problems)) is not None]
  return Version(start, default, tuple(periods)) if len(problems) == count else None


def _period(where: str, raw: Any, problems: list[str]) -> Period | None:
  """Parse one period; None when it has a problem.

  Args:
    where: Configuration path used in validation messages.
    raw: Untrusted configuration mapping being parsed.
    problems: List receiving validation messages.

  Returns:
    Parsed value, or ``None`` when validation fails.
  """
  if not isinstance(raw, Mapping):
    problems.append(f"{where}: must be a mapping")
    return None
  count = len(problems)
  tariff = _tariff(where, raw, problems)
  days = _days(where, raw.get("days", "all"), problems)
  times: list[time] = []
  for key in ("start", "end"):
    try:
      times.append(time.fromisoformat(str(raw.get(key))))
    except ValueError:
      problems.append(f"{where}.{key}: not a time HH:MM")
  return Period(tariff, days, times[0], times[1]) if len(problems) == count else None


def _days(where: str, raw: Any, problems: list[str]) -> frozenset[int]:
  """Parse a day group, a day name or a list of them into weekday numbers, Monday being 0.

  Args:
    where: Configuration path used in validation messages.
    raw: Untrusted configuration mapping being parsed.
    problems: List receiving validation messages.

  Returns:
    Parsed value, or ``None`` when validation fails.
  """
  days: set[int] = set()
  for item in raw if isinstance(raw, list) else [raw]:
    name = str(item).strip().lower()
    if name in DAY_GROUPS:
      days.update(DAY_GROUPS[name])
    elif name[:3] in DAY_NAMES and len(name) == 3:
      days.add(DAY_NAMES.index(name))
    else:
      problems.append(f"{where}.days: unknown day {item!r}")
  return frozenset(days)


def _tariff(where: str, raw: Any, problems: list[str]) -> Tariff:
  """Parse the name, low flag and prices of a tariff.

  Args:
    where: Configuration path used in validation messages.
    raw: Untrusted configuration mapping being parsed.
    problems: List receiving validation messages.

  Returns:
    Parsed value, or ``None`` when validation fails.
  """
  if not isinstance(raw, Mapping):
    problems.append(f"{where}: must be a mapping")
    return Tariff("")
  prices: list[float | None] = []
  for key in ("import", "export"):
    value = raw.get(key)
    if value is None:
      prices.append(None)
    elif is_number(value):
      prices.append(float(value))
    else:
      problems.append(f"{where}.{key}: must be a finite number")
      prices.append(None)
  return Tariff(str(raw.get("name", "")), bool(raw.get("low", False)), prices[0], prices[1])


