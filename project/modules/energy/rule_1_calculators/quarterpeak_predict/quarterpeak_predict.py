"""Calculator ``quarterpeak_predict``: follow the quarter-hour peak of one device.

Public API:

  - ``QuarterpeakPredict``: the ``Rule`` that follows the peak. The entry of the device is published under ``peaks``:

    ::

      {
        "peaks": {
          device id: {
            "result": PeakResult,
            "duration_left": int,
            "updated": bool,
            "run": entity,
            "predict": entity,
            "predict_prev": entity,
            "power_mean": entity (only when configured),
          },
        },
      }

    - ``result``: the numbers of the running quarter hour (an immutable snapshot, all power in kW):

      - ``energy_run``: energy used since the quarter began, in kWh
      - ``power_mean``: mean power since the quarter began
      - ``predict``: the expected quarter average if the current power continues
      - ``predict_lin``: the same with the mean power so far
      - ``predict_alt``: the same with the larger of current and mean power
      - ``prev_predict``, ``prev_lin``, ``prev_alt``: the final values of the previous quarter
      - ``idx``, ``slot_current``, ``slot_predict``: the 30 slots of the quarter, 30 seconds each.
        ``slot_current`` holds the energy of each slot as power over the full quarter, so the slots add up from zero at the start
        to the quarter peak at the end; ``slot_predict`` holds the prediction of the quarter average at each slot.
    - ``duration_left``: seconds until the quarter ends (900 at its start).
    - ``updated``: False when the latest tick had no usable reading and the values are the previous ones.
    - The entity names are the output settings, copied so that an actor can publish the values.

Settings:

  - ``peak_device``: the device id of the topology; required.
  - The output entities, which an actor publishes:

    - ``run_entity``
    - ``predict_entity``
    - ``predict_prev_entity``
    - ``power_mean_entity`` (optional)
  - The datasource fields it reads:

    - ``energy_field`` (default ``energy_in``)
    - ``power_field`` (default ``power_in``)
    - ``timestamp_field`` (default ``time``, the current time).

Behavior:

  - The input is the ``measurements`` calculator (one input).
  - To follow more devices, add one rule per device.
  - The entry appears after the first good reading.
    Before that the rule publishes nothing, and its readers stop for that tick.
  - The grid operator bills on the highest quarter average, so ``predict`` is the value
    that ``quarterpeak_guard`` compares with the limit.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import ClassVar

# OWN MODULES
from core import AppContext

from ...model.config import RuleConfig
from ...model.model import EnergyModel
from ...result_store import ResultStore
from ...rule import PipelineState, Rule
from .quarterpeak import QuarterPeak


# =============================================================================
# PEAK PREDICT CALCULATOR CLASS
# =============================================================================
class QuarterpeakPredict(Rule):
  """Predict the quarter peak of one device from the measurements.
  Attributes:
    _SETTINGS: Setting keys the rule accepts.
    _OUTPUTS: Setting keys of the output entities that must be configured, with the key each has in the result.
    _SOURCES: Setting keys of the datasource fields, with the default field of each; ``time`` is the current time.
    _device: Internal. Device id of the topology.
    _peak: Internal. The quarter-peak tracker of the device.
    _outputs: Internal. The output entities by result key.
    _has_data: Internal. True once the device has had a good reading.
    _power_missing: Internal. Whether the power reading was missing on the last tick, so the warning is logged once per change.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _OUTPUTS: ClassVar[dict[str, str]] = {"run_entity": "run", "predict_entity": "predict", "predict_prev_entity": "predict_prev"}
  _SOURCES: ClassVar[dict[str, str]] = {"energy_field": "energy_in", "power_field": "power_in", "timestamp_field": "time"}
  _SETTINGS: ClassVar[frozenset[str]] = frozenset({"peak_device", "power_mean_entity", *_OUTPUTS, *_SOURCES})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and its ``QuarterPeak``.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: a setting is missing or invalid.
    """
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    self._outputs: dict[str, str] = {}
    self._has_data = False
    self._power_missing = False
    try:
      self._device = self._required_name("peak_device")
    except ValueError as error:
      raise ValueError("; ".join([*problems, str(error)])) from None
    if self._device not in self._model.devices:
      raise ValueError("; ".join([*problems, f"{where}.settings.peak_device: {self._device} is not a device of the topology"]))
    for key, result_key in self._OUTPUTS.items():
      value = self._settings.get(key)
      if not isinstance(value, str) or not value.strip():
        problems.append(f"{where}.settings.{key}: required entity")
      else:
        self._outputs[result_key] = value.strip()
    if "power_mean_entity" in self._settings:
      value = self._settings["power_mean_entity"]
      if not isinstance(value, str) or not value.strip():
        problems.append(f"{where}.settings.power_mean_entity: must be an entity")
      else:
        self._outputs["power_mean"] = value.strip()
    fields: dict[str, str] = {}
    for key, default in self._SOURCES.items():
      text = str(self._settings.get(key, default)).strip()
      if not (key == "timestamp_field" and text == "time") and text not in self._model.devices[self._device]["data"]:
        problems.append(f"{where}.settings.{key}: {text} is not in the datasource")
      fields[key] = text
    if problems:
      raise ValueError("; ".join(problems))
    self._peak = QuarterPeak(fields["power_field"], fields["energy_field"], fields["timestamp_field"], self._outputs["run"], self._outputs["predict"], self._outputs["predict_prev"])

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Update the tracker from the measurements and store the result.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: The measurements have no current result.
    """
    # One input, so the list holds one value; the call stops the tick silently when it is missing.
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    values = measured["values"].get(self._device, {})
    power_missing = self._peak.inp_power not in values
    if power_missing != self._power_missing:
      if power_missing:
        self._logger.warning("%s: no %s reading of %s; counted as 0 kW", self.name, self._peak.inp_power, self._device)
      self._power_missing = power_missing
    updated = self._peak.update(int(self._at), values)
    self._has_data = self._has_data or updated
    if self._has_data:
      entry = {"result": self._peak.result(), "duration_left": self._peak.duration_left, "updated": updated, **self._outputs}
      self._store_result({"peaks": {self._device: entry}})
