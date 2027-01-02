"""Calculator ``aggregate``: derive sensors from measurements and total them per hour and per day.

Public API:

  - ``Aggregate``: the ``Rule`` that derives the sensors. Its result is one entry per sensor:

    ::

      {
        "home_base": {
          "now": rate or None,
          "last": {"hour": record, "day": record},
          "per": ["hour", "day"],
        },
      }

    - ``now``: the rate of the last interval, in the unit of the terms per hour (kW for kWh meters); None without an interval.
    - ``per``: the periods that are totalled, so a rule that reads the sensor can check them.
    - ``last``: the last completed period per ``per`` entry; a record has ``start``, ``amount``, ``seconds`` and ``mean`` (see ``energy/aggregate/series.py``).
      The ``week_profile`` calculator learns from the hour records.

Settings:

  - ``min_samples``: the intervals an hour needs to count (required, at least 1).
  - ``sensors``: the sensors by name (required); each one has:

    - ``source``: the ``device.field`` that the sensor is based on (required)
    - ``plus``: a list of ``device.field`` added to the source (default: none)
    - ``minus``: a list of ``device.field`` subtracted from the source, for example the car (default: none)
    - ``per``: ``hour``, ``day`` or a list of both; the periods to total (default: none, only ``now`` is derived)

Behavior:

  - The input is the ``measurements`` calculator (one input). Whether a field is a meter comes from ``cumulative`` in the topology.
  - A meter term adds the difference of the meter over the interval; another term adds its value times the interval time in hours.
    An amount below 0 is taken as 0.
  - An interval is left out when a term has no value, or when it is longer than 600 seconds.
  - Nothing is saved. The hour and the day in progress start again after a restart.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from core.utils import is_number

from ...aggregate.series import Series, interval_amount
from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule

# =============================================================================
# GLOBALS
# =============================================================================
_MAX_GAP_SECONDS = 600.0
_PERIODS = ("hour", "day")


# =============================================================================
# SENSOR HELPER CLASS
# =============================================================================
class _Sensor:
  """One configured sensor.

  Attributes:
    name: Name of the sensor.
    terms: Pairs of ``(device, field, sign)``.
    periods: Periods to total.
    series: Collector of the intervals.
    last: Last completed record per period.
    now: Rate of the last interval.
  """

  def __init__(self, name: str, terms: list[tuple[str, str, int]], periods: list[str], min_samples: int) -> None:
    """Create the sensor."""
    self.name = name
    self.terms = terms
    self.periods = periods
    self.series = Series(min_samples, day="day" in periods)
    self.last: dict[str, dict[str, Any]] = {}
    self.now: float | None = None


# =============================================================================
# AGGREGATE CALCULATOR CLASS
# =============================================================================
class Aggregate(Rule):
  """Derive sensors from measurements and total them per hour and per day.

  Attributes:
    _SETTINGS: Setting keys accepted by this calculator.
    _sensors: Internal. The configured sensors.
    _previous: Internal. Readings of the previous tick by ``device.field``.
    _previous_at: Internal. Timestamp of the previous tick, or None.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"min_samples", "sensors"})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the sensors.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: The input or a setting is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    min_samples = self._settings.get("min_samples")
    if not is_number(min_samples, integer=True, minimum=1):
      problems.append(f"{where}.settings.min_samples: required, a whole number of at least 1")
      min_samples = 1
    self._sensors: list[_Sensor] = []
    raw = self._settings.get("sensors")
    if not isinstance(raw, dict) or not raw:
      problems.append(f"{where}.settings.sensors: required, a mapping of sensor name to its settings")
      raw = {}
    for name, spec in raw.items():
      sensor = self._build_sensor(f"{where}.settings.sensors.{name}", str(name), spec, min_samples, problems)
      if sensor is not None:
        self._sensors.append(sensor)
    if problems:
      raise ValueError("; ".join(problems))
    self._previous: dict[str, float] = {}
    self._previous_at: float | None = None

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Derive every sensor for this tick and store the result.

    Args:
      state: Run state of the tick, shared with the other rules.
    """
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    values, cumulative = measured["values"], measured.get("cumulative", {})
    current = {f"{device}.{field}": value for device, fields in values.items() for field, value in fields.items()}
    seconds = None if self._previous_at is None else self._at - self._previous_at
    moment = self.ctx.store.local_time.timestamp_to_datetime(int(self._at))
    for sensor in self._sensors:
      rate: float | None = None
      amount = None
      if seconds is not None and 0 < seconds <= _MAX_GAP_SECONDS:
        amount = self._amount(sensor, current, cumulative, seconds)
        rate = None if amount is None else amount * 3600 / seconds
      sensor.now = rate
      if seconds is None or seconds <= 0:
        continue
      for period, record in sensor.series.add(moment, seconds if amount is not None else 0.0, amount):
        if period in sensor.periods:
          sensor.last[period] = record
    self._previous, self._previous_at = current, self._at
    self._store_result({sensor.name: {"now": sensor.now, "last": dict(sensor.last), "per": list(sensor.periods)} for sensor in self._sensors})

  def snapshot(self, level: str = "info") -> dict[str, Any] | None:
    """Return the result, and at ``debug`` level also the hour and day in progress of every sensor.

    Args:
      level: ``info`` or ``debug``.

    Returns:
      dict[str, Any] | None: The report, or None without a result.
    """
    report = super().snapshot(level)
    if report is None or level != "debug":
      return report
    by_name = {sensor.name: sensor for sensor in self._sensors}
    return {name: {**entry, "progress": by_name[name].series.state()} if name in by_name else entry for name, entry in report.items()}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _build_sensor(self, where: str, name: str, spec: Any, min_samples: int, problems: list[str]) -> _Sensor | None:
    """Return the sensor of a configuration, or None after adding the problems."""
    if not isinstance(spec, dict):
      problems.append(f"{where}: must be a mapping")
      return None
    unknown = set(spec) - {"source", "plus", "minus", "per"}
    if unknown:
      problems.append(f"{where}: unknown keys {sorted(unknown)}")
    before = len(problems)
    terms: list[tuple[str, str, int]] = []
    source = spec.get("source")
    sources = [(source, 1)] if isinstance(source, str) else []
    if not sources:
      problems.append(f"{where}.source: required, a device.field")
    for key, sign in (("plus", 1), ("minus", -1)):
      items = spec.get(key, [])
      if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        problems.append(f"{where}.{key}: must be a list of device.field")
        continue
      sources += [(item, sign) for item in items]
    for text, sign in sources:
      device, _, field = text.rpartition(".")
      if field not in self._model.devices.get(device, {}).get("data", {}):
        problems.append(f"{where}: {text} is not a device.field of the topology")
      else:
        terms.append((device, field, sign))
    per = spec.get("per", [])
    periods = [per] if isinstance(per, str) else per
    if not isinstance(periods, list) or any(period not in _PERIODS for period in periods):
      problems.append(f"{where}.per: must be hour, day or a list of them")
      periods = []
    if len(problems) > before:
      return None
    return _Sensor(name, terms, list(periods), min_samples)

  def _amount(self, sensor: _Sensor, current: dict[str, float], cumulative: dict[str, dict[str, bool]], seconds: float) -> float | None:
    """Return the amount of a sensor over the last interval, or None when a term has no value."""
    total = 0.0
    for device, field, sign in sensor.terms:
      key = f"{device}.{field}"
      term = interval_amount(self._previous.get(key), current.get(key), bool(cumulative.get(device, {}).get(field)), seconds)
      if term is None:
        return None
      total += sign * term
    return max(0.0, total)
