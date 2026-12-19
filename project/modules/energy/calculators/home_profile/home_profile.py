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
from typing import Any

# OWN MODULES
from modules.persist import Persist

from ...rule import Rule
from .profile import ConsumptionProfile


# =============================================================================
# HOME PROFILE CALCULATOR CLASS
# =============================================================================
class HomeProfile(Rule):
  """Learn the expected home power per hour of the week."""

  OPTIONS = frozenset({"home", "file", "weeks", "min_samples"})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the profile and restore it from its file.

    Raises:
      ValueError: The input or an option is invalid."""
    super().__init__(*args, **kwargs)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.spec.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self.home = str(self.options.get("home", "total"))
    if self.home not in self.model.devices:
      problems.append(f"{where}.options.home: {self.home} is not a device of the topology")
    numbers: list[int] = []
    for key, default in (("weeks", 8), ("min_samples", 30)):
      value = self.options.get(key, default)
      if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        problems.append(f"{where}.options.{key}: must be a whole number of at least 1")
        value = default
      numbers.append(value)
    self.persist: Persist | None = None
    name = self.options.get("file", "")
    if not isinstance(name, str):
      problems.append(f"{where}.options.file: must be text")
    elif name:
      root = Path(self.ctx.store.project_root).resolve()
      path = (root / name).resolve()
      if path.is_relative_to(root):
        self.persist = Persist(path, logger=self.logger)
      else:
        problems.append(f"{where}.options.file: {name} escapes the project root")
    if problems:
      raise ValueError("; ".join(problems))
    self.profile = ConsumptionProfile(numbers[0], numbers[1])
    if self.persist is not None and not self.profile.load_state(self.persist.load(None)):
      self.logger.info("%s starts empty; no valid stored profile", self.name)

  async def on_tick(self, data: dict[str, Any]) -> None:
    """Add the home power and store the power expected now."""
    measured = self.read(self.spec.input[0])
    if measured is None:
      return
    moment = self.ctx.store.local_time.tstamp_to_dt(int(data["at"]))
    folded = self.profile.add(moment, measured["values"].get(self.home, {}).get("power_in"))
    if folded and self.persist is not None:
      await asyncio.to_thread(self.persist.save, self.profile.to_state())
    self.put({"expected": self.profile.expected(moment), "source": self.profile})
