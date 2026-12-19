"""Calculator ``peak_limit``: the quarter-peak limit and the protection levels.

The limit depends on the balance mode, a runtime setting that the user changes in Home Assistant: in ``quarter_peak_preset`` it is the preset setting,
in ``quarter_peak_target`` the year mean plus ``target_margin`` (at least ``peak_floor``), in any other mode ``peak_default``. The guard sits
``guard_margin`` below the limit and never below ``peak_floor``. Protection starts at ``enter_ratio`` of the guard and ends at ``release_ratio`` of it.

Its one input is the ``measurements`` calculator. Options: ``mode`` and ``preset`` (names of runtime settings of the topology settings, default
``mode`` and ``peak_preset``), ``year_mean_device`` and ``year_mean_field`` (the datasource field of the rolling mean of the quarter peaks, default
``grid`` and ``year_mean``; a device without that field has a mean of zero), ``peak_default`` (2.5), ``peak_floor`` (2.5), ``guard_margin`` (0.2),
``enter_ratio`` (0.90), ``release_ratio`` (0.80) and ``target_margin`` (0.3). A setting that is missing or not a number counts as mode ``manual_idle``
and preset ``peak_default``.

The result is ``{"limit", "guard", "enter", "release"}`` in kW."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import Any

# OWN MODULES
from ...rule import Rule

# =============================================================================
# GLOBALS
# =============================================================================
PRESET_MODE = "quarter_peak_preset"
TARGET_MODE = "quarter_peak_target"
NUMBERS = {"peak_default": 2.5, "peak_floor": 2.5, "guard_margin": 0.2, "enter_ratio": 0.90, "release_ratio": 0.80, "target_margin": 0.3}
NAMES = {"mode": "mode", "preset": "peak_preset", "year_mean_device": "grid", "year_mean_field": "year_mean"}


# =============================================================================
# PEAK LIMIT CALCULATOR CLASS
# =============================================================================
class PeakLimit(Rule):
  """Give the quarter-peak limit and the protection levels of the current balance mode."""

  OPTIONS = frozenset({*NUMBERS, *NAMES})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule.

    Raises:
      ValueError: The input or an option is invalid."""
    super().__init__(*args, **kwargs)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.spec.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self.numbers: dict[str, float] = {}
    for key, default in NUMBERS.items():
      value = self.options.get(key, default)
      if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        problems.append(f"{where}.options.{key}: must be a number of at least 0")
      self.numbers[key] = float(value) if isinstance(value, (int, float)) else default
    self.names = {key: str(self.options.get(key, default)) for key, default in NAMES.items()}
    for key in ("mode", "preset"):
      if self.names[key] not in self.model.settings:
        problems.append(f"{where}.options.{key}: {self.names[key]} is not in the settings")
    if self.names["year_mean_device"] not in self.model.devices:
      problems.append(f"{where}.options.year_mean_device: {self.names['year_mean_device']} is not a device of the topology")
    if problems:
      raise ValueError("; ".join(problems))

  def on_tick(self, data: dict[str, Any]) -> None:
    """Store the limit and the levels of this tick."""
    measured = self.read(self.spec.input[0])
    if measured is None:
      return
    numbers, settings = self.numbers, measured["settings"]
    mode = settings.get(self.names["mode"])
    if mode == PRESET_MODE:
      limit = self.preset(settings.get(self.names["preset"]))
    elif mode == TARGET_MODE:
      mean = measured["values"].get(self.names["year_mean_device"], {}).get(self.names["year_mean_field"], 0.0)
      limit = max(numbers["peak_floor"], mean + numbers["target_margin"])
    else:
      limit = numbers["peak_default"]
    guard = max(numbers["peak_floor"], limit - numbers["guard_margin"])
    self.put({"limit": limit, "guard": guard, "enter": numbers["enter_ratio"] * guard, "release": numbers["release_ratio"] * guard})

  def preset(self, text: str | None) -> float:
    """Return the preset limit in kW, at least zero; ``peak_default`` when the setting is missing or not a number."""
    try:
      value = float(text or "")
    except ValueError:
      return self.numbers["peak_default"]
    return max(0.0, value) if math.isfinite(value) else self.numbers["peak_default"]
