"""Calculator ``quarterpeak_limit``: the quarter-peak limit and the protection levels.

Public API:

  - ``QuarterpeakLimit``: the ``Rule`` that derives the limits. Its result is a dict with four values,
    all in kW and all derived from one ``limit``:

    ::

      {
        "limit": <float>,
        "guard": <float>,
        "enter": <float>,
        "release": <float>,
      }

    - ``limit``: the quarter peak the user wants to stay below.
      It follows the mode (preset, year mean, month peak, or ``peak_floor``).
    - ``guard``: the working limit of the protection,
      ``max(peak_floor, limit - guard_margin)``.
      It sits a little below the limit, so the protection reacts before the limit is reached.
    - ``enter``: ``enter_ratio * guard``.
      ``quarterpeak_guard`` starts protecting when the predicted quarter average reaches this.
    - ``release``: ``release_ratio * guard``.
      ``quarterpeak_guard`` stops protecting when the predicted quarter average falls to this or below.
      It is lower than ``enter``, so the protection does not switch on and off around one value.

    Example with ``limit`` 5.0, ``guard_margin`` 0.2, ``enter_ratio`` 0.90, ``release_ratio`` 0.80:
    ``guard`` is 4.8, ``enter`` 4.32 and ``release`` 3.84.

Settings:

  - All required, no defaults:

    - ``grid_device``: the topology device that carries the measured peaks
    - ``mode_entity``: name of the entity that selects the limit
    - ``preset_entity``: name of the entity with the preset limit in kW
    - ``peak_floor``: the lowest limit and guard in kW
    - ``guard_margin``: how far the guard sits below the limit in kW
    - ``enter_ratio``: protection starts at this fraction of the guard
    - ``release_ratio``: protection ends at this fraction of the guard

  The device fields are fixed:
  ``year_mean`` (rolling year mean of the quarter peaks)
  and ``month_peak`` (highest quarter peak of the month so far).
  A device without such a field has a value of zero, so the limit becomes ``peak_floor``; this is logged once as a warning while the reading is missing.

Behavior:

  - The input is the ``measurements`` calculator (one input).
  - The limit depends on the balance mode,
    a runtime setting that the user changes in Home Assistant.
    In ``quarter_peak_preset`` it is the preset setting;
    in ``quarter_peak_year`` the year mean (at least ``peak_floor``);
    in ``quarter_peak_month`` the month peak so far (at least ``peak_floor``);
    in any other mode ``peak_floor``.
  - The guard sits ``guard_margin`` below the limit and never below ``peak_floor``.
  - Protection starts at ``enter_ratio`` of the guard and ends at ``release_ratio`` of it.
  - A setting that is missing or not a number counts as mode ``manual_idle``
    and preset ``peak_floor``. A preset text that is no number is logged as a warning, once for each value.
  - The values are only valid for the current tick: the mode, the preset and the peaks can change.
    ``quarterpeak_guard`` reads them every tick, so no rule keeps an old limit.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from typing import ClassVar

# OWN MODULES
from core import AppContext
from core.utils import is_number

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule


# =============================================================================
# PEAK LIMIT CALCULATOR CLASS
# =============================================================================
class QuarterpeakLimit(Rule):
  """Calculate the quarter-peak limit and protection thresholds for the current balance mode.

  Attributes:
    _SETTINGS: ClassVar. Supported setting names.
    _SOURCES_PER_MODE: ClassVar. For each mode, the device field its limit follows, or None for the preset setting.
    _ENTITY_KEYS: ClassVar. Required setting keys of the named entities, with the key each has in ``_names``.
    _THRESHOLD_KEYS: ClassVar. Required numbers: floor and margin in kW, and two ratios.
    _numbers: Internal. Validated numeric setting values.
    _bad_preset: Internal. The last preset text that was no number, so the warning is logged once.
    _field_missing: Internal. Whether the peak-source reading was missing on the last tick, so the warning is logged once.
    _names: Internal. Validated topology names for settings and the rolling mean.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _SOURCES_PER_MODE: ClassVar[dict[str, str | None]] = {
    "quarter_peak_preset": None,
    "quarter_peak_year": "year_mean",
    "quarter_peak_month": "month_peak",
  }
  _ENTITY_KEYS: ClassVar[dict[str, str]] = {"mode_entity": "mode", "preset_entity": "preset"}
  _THRESHOLD_KEYS: ClassVar[tuple[str, ...]] = ("peak_floor", "guard_margin", "enter_ratio", "release_ratio")
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"grid_device", *_ENTITY_KEYS, *_THRESHOLD_KEYS})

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
      ValueError: An input, setting, or device is invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self._numbers: dict[str, float] = {}
    self._bad_preset: str | None = None
    self._field_missing = False
    for key in self._THRESHOLD_KEYS:
      value = self._settings.get(key)
      if value is None:
        problems.append(f"{where}.settings.{key}: required")
      elif not is_number(value, minimum=0):
        problems.append(f"{where}.settings.{key}: must be a number of at least 0")
      self._numbers[key] = float(value) if is_number(value) else 0.0
    self._names: dict[str, str] = {}
    for key, name in self._ENTITY_KEYS.items():
      value = self._settings.get(key)
      if not isinstance(value, str) or not value:
        problems.append(f"{where}.settings.{key}: required")
      elif value not in self._model.settings:
        problems.append(f"{where}.settings.{key}: {value} is not in the settings")
      self._names[name] = value if isinstance(value, str) else ""
    device = self._settings.get("grid_device")
    if not isinstance(device, str) or not device:
      problems.append(f"{where}.settings.grid_device: required")
    elif device not in self._model.devices:
      problems.append(f"{where}.settings.grid_device: {device} is not a device of the topology")
    self._names["device"] = device if isinstance(device, str) else ""
    if problems:
      raise ValueError("; ".join(problems))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Select the current quarter-peak limit and publish its guard, entry, and release levels.

    Args:
      state: Run state of the current pipeline tick.
    """
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    numbers, settings = self._numbers, measured["settings"]
    mode = settings.get(self._names["mode"])
    if mode not in self._SOURCES_PER_MODE:
      limit = numbers["peak_floor"]
    elif (field := self._SOURCES_PER_MODE[mode]) is None:
      limit = self._preset(settings.get(self._names["preset"]))
    else:
      reading = measured["values"].get(self._names["device"], {}).get(field)
      if reading is None and not self._field_missing:
        self._logger.warning("%s: %s of %s has no reading; the limit falls back to peak_floor", self.name, field, self._names["device"])
      self._field_missing = reading is None
      limit = max(numbers["peak_floor"], reading or 0.0)
    guard = max(numbers["peak_floor"], limit - numbers["guard_margin"])
    self._store_result({"limit": limit, "guard": guard, "enter": numbers["enter_ratio"] * guard, "release": numbers["release_ratio"] * guard})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _preset(self, text: str | None) -> float:
    """Convert a preset setting to a non-negative kW limit.

    Args:
      text: Preset setting text, or None when unavailable.

    Returns:
      The finite non-negative preset value, or the configured default.
    """
    try:
      value = float(text or "")
    except ValueError:
      value = math.nan
    if not math.isfinite(value):
      if text is not None and text.strip().lower() not in ("", "unknown", "unavailable") and text != self._bad_preset:
        self._logger.warning("%s: the preset %r is no number; the limit falls back to peak_floor", self.name, text)
      self._bad_preset = text
      return self._numbers["peak_floor"]
    self._bad_preset = None
    return max(0.0, value)
