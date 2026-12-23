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
from typing import ClassVar

# OWN MODULES
from core import AppContext

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore


# =============================================================================
# PEAK LIMIT CALCULATOR CLASS
# =============================================================================
class PeakLimit(Rule):
  """Calculate the quarter-peak limit and protection thresholds for the current balance mode.

  Attributes:
    _OPTIONS: ClassVar. Supported option names.
    _PRESET_MODE: ClassVar. Setting value that selects the configured preset.
    _TARGET_MODE: ClassVar. Setting value that selects the rolling-mean target.
    _NUMBERS: ClassVar. Default limits, margins, and ratios; powers are in kW.
    _NAMES: ClassVar. Default topology setting and datasource names.
    _numbers: Internal. Validated numeric option values.
    _names: Internal. Validated topology names for settings and the rolling mean."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _PRESET_MODE: ClassVar[str] = "quarter_peak_preset"
  _TARGET_MODE: ClassVar[str] = "quarter_peak_target"
  _NUMBERS: ClassVar[dict[str, float]] = {
    "peak_default": 2.5,
    "peak_floor": 2.5,
    "guard_margin": 0.2,
    "enter_ratio": 0.90,
    "release_ratio": 0.80,
    "target_margin": 0.3,
  }
  _NAMES: ClassVar[dict[str, str]] = {"mode": "mode", "preset": "peak_preset", "year_mean_device": "grid", "year_mean_field": "year_mean"}
  _OPTIONS: ClassVar[frozenset[str]] = frozenset({*_NUMBERS, *_NAMES})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and validate inputs, numeric limits, settings, and mean device.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An input, option, setting, or device is invalid."""
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self._numbers: dict[str, float] = {}
    for key, default in self._NUMBERS.items():
      value = self._options.get(key, default)
      if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        problems.append(f"{where}.options.{key}: must be a number of at least 0")
      self._numbers[key] = float(value) if isinstance(value, (int, float)) else default
    self._names = {key: str(self._options.get(key, default)) for key, default in self._NAMES.items()}
    for key in ("mode", "preset"):
      if self._names[key] not in self._model.settings:
        problems.append(f"{where}.options.{key}: {self._names[key]} is not in the settings")
    if self._names["year_mean_device"] not in self._model.devices:
      problems.append(f"{where}.options.year_mean_device: {self._names['year_mean_device']} is not a device of the topology")
    if problems:
      raise ValueError("; ".join(problems))

  def _run(self, state: PipelineState) -> None:
    """Select the current quarter-peak limit and publish its guard, entry, and release levels.

    Args:
      state: Run state of the current pipeline tick."""
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    numbers, settings = self._numbers, measured["settings"]
    mode = settings.get(self._names["mode"])
    if mode == self._PRESET_MODE:
      limit = self._preset(settings.get(self._names["preset"]))
    elif mode == self._TARGET_MODE:
      mean = measured["values"].get(self._names["year_mean_device"], {}).get(self._names["year_mean_field"], 0.0)
      limit = max(numbers["peak_floor"], mean + numbers["target_margin"])
    else:
      limit = numbers["peak_default"]
    guard = max(numbers["peak_floor"], limit - numbers["guard_margin"])
    self._store_result({"limit": limit, "guard": guard, "enter": numbers["enter_ratio"] * guard, "release": numbers["release_ratio"] * guard})

  def _preset(self, text: str | None) -> float:
    """Convert a preset setting to a non-negative kW limit.

    Args:
      text: Preset setting text, or None when unavailable.

    Returns:
      The finite non-negative preset value, or the configured default."""
    try:
      value = float(text or "")
    except ValueError:
      return self._numbers["peak_default"]
    return max(0.0, value) if math.isfinite(value) else self._numbers["peak_default"]
