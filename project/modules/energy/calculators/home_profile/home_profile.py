"""Calculator ``home_profile``: learn the home power per hour of the week.

Options: ``home`` (default ``total``), the device whose ``power_in`` is the home consumption; ``file`` (default empty), a JSON file inside the
project root that restores and saves the profile (without it the profile is not kept); ``weeks`` (default 8) and ``min_samples`` (default 30), see
``profile.py``. Its one input is the ``measurements`` calculator.

The result is ``{"expected": kW or None, "source": ConsumptionProfile}``; ``expected`` is None while the slot of the hour has no data. The file is
saved when an hour completed, in a worker thread."""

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
from modules.persist import Persist

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore
from .profile import ConsumptionProfile


# =============================================================================
# HOME PROFILE CALCULATOR CLASS
# =============================================================================
class HomeProfile(Rule):
  """Learn the expected home power per hour of the week.

  Attributes:
    _OPTIONS: Option keys accepted by this calculator.
    _home: Internal. Device whose ``power_in`` measures household consumption.
    _persist: Internal. Optional persistent store for the learned profile.
    _profile: Internal. Learned household power profile."""

  _OPTIONS: ClassVar[frozenset[str]] = frozenset({"home", "file", "weeks", "min_samples"})

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the profile and restore it from its file.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: The input or an option is invalid."""
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self._home = str(self._options.get("home", "total"))
    if self._home not in self._model.devices:
      problems.append(f"{where}.options.home: {self._home} is not a device of the topology")
    numbers: list[int] = []
    for key, default in (("weeks", 8), ("min_samples", 30)):
      value = self._options.get(key, default)
      if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        problems.append(f"{where}.options.{key}: must be a whole number of at least 1")
        value = default
      numbers.append(value)
    self._persist: Persist | None = None
    name = self._options.get("file", "")
    if not isinstance(name, str):
      problems.append(f"{where}.options.file: must be text")
    elif name:
      root = Path(self.ctx.store.project_root).resolve()
      path = (root / name).resolve()
      if path.is_relative_to(root):
        self._persist = Persist(path, logger=self._logger)
      else:
        problems.append(f"{where}.options.file: {name} escapes the project root")
    if problems:
      raise ValueError("; ".join(problems))
    self._profile = ConsumptionProfile(numbers[0], numbers[1])
    if self._persist is not None and not self._profile.load_state(self._persist.load(None)):
      self._logger.info("%s starts empty; no valid stored profile", self.name)

  async def _run(self, state: PipelineState) -> None:
    """Add the home power and store the power expected now.

    Args:
      state: Run state of the tick, shared with the other rules."""
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    moment = self.ctx.store.local_time.tstamp_to_dt(int(self._at))
    folded = self._profile.add(moment, measured["values"].get(self._home, {}).get("power_in"))
    if folded and self._persist is not None:
      await asyncio.to_thread(self._persist.save, self._profile.to_state())
    self._store_result({"expected": self._profile.expected(moment), "source": self._profile})
