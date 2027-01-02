"""Calculator ``week_profile``: learn the expected value per hour of the week of ``aggregate`` sensors.

Public API:

  - ``WeekProfileRule``: the ``Rule`` that learns. Its result is one entry per sensor:

    ::

      {
        "home_base": {
          "expected": value or None,
          "deviation": value or None,
          "profile": WeekProfile,
        },
      }

    - ``expected``: the mean of this hour of the week over the last ``weeks`` weeks, in the unit of the sensor per hour (kW for kWh meters);
      None while the slot has no data.
    - ``deviation``: the standard deviation of those weekly hour means; None when ``expected`` is None, 0 while the slot holds one week.
    - ``profile``: the profile itself (see ``profile.py``), so a rule that looks ahead (``battery_plan``) can ask for a later hour.

Settings:

  - ``file``: a JSON file inside the project root that restores and saves the profiles (required; an empty text keeps nothing).
  - ``sensors``: the sensors to learn, by name of the ``aggregate`` sensor, each with ``weeks``, the number of weeks to average over (required, at least 1).
    The sensor needs ``hour`` in its ``per``.

Behavior:

  - The input is the ``aggregate`` calculator (one input).
  - The mean of every newly completed hour is added to the slot of its weekday and hour. The file is saved then, in a worker thread.
  - A sensor that is not in the input is skipped with a warning. A sensor without ``hour`` in its ``per`` is skipped with one error.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

# OWN MODULES
from core import AppContext
from core.utils import is_number
from modules.persist import Persist

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule
from .profile import WeekProfile


# =============================================================================
# WEEK PROFILE CALCULATOR CLASS
# =============================================================================
class WeekProfileRule(Rule):
  """Learn the expected value per hour of the week of aggregate sensors.

  Attributes:
    _SETTINGS: Setting keys accepted by this calculator.
    _profiles: Internal. Profile per sensor name.
    _seen: Internal. Start of the last hour that was added, per sensor name.
    _reported: Internal. Sensors that were reported to lack ``hour`` in ``per``.
    _persist: Internal. Optional persistent store for the profiles.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"file", "sensors"})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the profiles and restore them from the file.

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
      problems.append(f"{where}.input: needs exactly one input, the aggregate sensors")
    self._profiles: dict[str, WeekProfile] = {}
    raw = self._settings.get("sensors")
    if not isinstance(raw, dict) or not raw:
      problems.append(f"{where}.settings.sensors: required, a mapping of sensor name to its settings")
      raw = {}
    for name, spec in raw.items():
      weeks = spec.get("weeks") if isinstance(spec, dict) and set(spec) == {"weeks"} else None
      if is_number(weeks, integer=True, minimum=1):
        self._profiles[str(name)] = WeekProfile(weeks)
      else:
        problems.append(f"{where}.settings.sensors.{name}: must be {{weeks: n}} with n a whole number of at least 1")
    self._persist: Persist | None = None
    file = self._required_name("file", allow_empty=True)
    if file:
      root = Path(self.ctx.store.project_root).resolve()
      path = (root / file).resolve()
      if path.is_relative_to(root):
        self._persist = Persist(path, logger=self._logger)
      else:
        problems.append(f"{where}.settings.file: {file} escapes the project root")
    if problems:
      raise ValueError("; ".join(problems))
    self._seen: dict[str, datetime] = {}
    self._reported: set[str] = set()
    self._restore()

  def _restore(self) -> None:
    """Load the profiles from the file."""
    if self._persist is None:
      return
    stored = self._persist.load(None)
    profiles = stored.get("profiles") if isinstance(stored, dict) else None
    for name, profile in self._profiles.items():
      if not (isinstance(profiles, dict) and profile.load_state(profiles.get(name))):
        self._logger.info("%s: sensor %s starts with an empty profile", self.name, name)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _run(self, state: PipelineState) -> None:
    """Add the hours that completed and store the values expected now.

    Args:
      state: Run state of the tick, shared with the other rules.
    """
    (sensors,) = self._read_inputs_or_stop(self.config.input[0])
    moment = self.ctx.store.local_time.timestamp_to_datetime(int(self._at))
    added = False
    result = {}
    for name, profile in self._profiles.items():
      sensor = sensors.get(name)
      if sensor is None:
        self._logger.warning("%s: sensor %s is not in the input", self.name, name)
        continue
      if "hour" not in sensor.get("per", []):
        if name not in self._reported:
          self._reported.add(name)
          self._logger.error("%s: sensor %s has no hour in its per, so it cannot be learned", self.name, name)
        continue
      record = sensor["last"].get("hour")
      if record is not None and self._seen.get(name) != record["start"]:
        self._seen[name] = record["start"]
        profile.add_hour(record["start"], record["mean"])
        added = True
      result[name] = {"expected": profile.expected(moment), "deviation": profile.deviation(moment), "profile": profile}
    if added and self._persist is not None:
      await asyncio.to_thread(self._persist.save, {"profiles": {name: profile.to_state() for name, profile in self._profiles.items()}})
    self._store_result(result)

  def snapshot(self, level: str = "info") -> dict[str, Any] | None:
    """Return the expected values and deviations now, the number of filled slots, and at ``debug`` level the filled slots.

    Args:
      level: ``info`` or ``debug``.

    Returns:
      dict[str, Any] | None: The report per sensor, or None without a result.
    """
    report = super().snapshot(level)
    if report is None:
      return None
    result: dict[str, Any] = {}
    for name, entry in report.items():
      filled = self._profiles[name].filled()
      result[name] = {"expected": entry["expected"], "deviation": entry["deviation"], "weeks": self._profiles[name].weeks, "filled_slots": len(filled)}
      if level == "debug":
        result[name]["slots"] = filled
    return result
