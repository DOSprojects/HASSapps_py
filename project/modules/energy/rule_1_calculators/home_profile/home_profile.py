"""Calculator ``home_profile``: learn the home power per hour of the week.

Public API:

  - ``HomeProfile``: the ``Rule`` that learns. Its result is:

    ::

      {
        "expected": kW or None,
        "source": ConsumptionProfile,
      }

    - ``expected``: the average home power in kW that was measured
      in this hour of the week during the last ``weeks`` weeks.
      It is None while the slot has fewer than ``min_samples`` samples.
    - ``source``: the profile itself,
      so a rule that looks ahead (``battery_plan``) can ask for the expected power of a later hour.

Settings:

  - ``home_device``: the device whose ``power_in`` is the home consumption (required).
  - ``file``: a JSON file inside the project root that restores and saves the profile
    (required; an empty text keeps nothing).
  - ``weeks`` (default 8)
  - ``min_samples`` (default 30)

  See ``profile.py``.

Behavior:

  - The input is the ``measurements`` calculator (one input).
  - The file is saved when an hour completed, in a worker thread.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import ClassVar

# OWN MODULES
from core import AppContext
from core.utils import is_number
from modules.persist import Persist

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule
from .profile import ConsumptionProfile


# =============================================================================
# HOME PROFILE CALCULATOR CLASS
# =============================================================================
class HomeProfile(Rule):
  """Learn the expected home power per hour of the week.

  Attributes:
    _SETTINGS: Setting keys accepted by this calculator.
    _home: Internal. Device whose ``power_in`` measures household consumption.
    _persist: Internal. Optional persistent store for the learned profile.
    _profile: Internal. Learned household power profile.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"home_device", "file", "weeks", "min_samples"})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the profile and restore it from its file.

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
    self._home = self._required_name("home_device")
    if self._home not in self._model.devices:
      problems.append(f"{where}.settings.home_device: {self._home} is not a device of the topology")
    numbers: list[int] = []
    for key, default in (("weeks", 8), ("min_samples", 30)):
      value = self._settings.get(key, default)
      if not is_number(value, integer=True, minimum=1):
        problems.append(f"{where}.settings.{key}: must be a whole number of at least 1")
        value = default
      numbers.append(value)
    self._persist: Persist | None = None
    name = self._required_name("file", allow_empty=True)
    if name:
      root = Path(self.ctx.store.project_root).resolve()
      path = (root / name).resolve()
      if path.is_relative_to(root):
        self._persist = Persist(path, logger=self._logger)
      else:
        problems.append(f"{where}.settings.file: {name} escapes the project root")
    if problems:
      raise ValueError("; ".join(problems))
    self._profile = ConsumptionProfile(numbers[0], numbers[1])
    if self._persist is not None and not self._profile.load_state(self._persist.load(None)):
      self._logger.info("%s starts empty; no valid stored profile", self.name)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _run(self, state: PipelineState) -> None:
    """Add the home power and store the power expected now.

    Args:
      state: Run state of the tick, shared with the other rules.
    """
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    moment = self.ctx.store.local_time.tstamp_to_dt(int(self._at))
    folded = self._profile.add(moment, measured["values"].get(self._home, {}).get("power_in"))
    if folded and self._persist is not None:
      await asyncio.to_thread(self._persist.save, self._profile.to_state())
    self._store_result({"expected": self._profile.expected(moment), "source": self._profile})
