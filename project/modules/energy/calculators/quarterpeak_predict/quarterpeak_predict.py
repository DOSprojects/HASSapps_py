"""Calculator ``quarterpeak_predict``: follow the quarter-hour peak of the configured devices.

Options: ``devices``, a mapping of device id to ``run``, ``predict`` and ``predict_prev`` (the output entities that an actor publishes), optionally
``power_mean`` (output entity), and optionally ``energy`` and ``power`` (datasource fields, default ``energy_in`` and ``power_in``) and ``tstamp`` (a
datasource field, default ``time`` for the current time). Its one input is the ``measurements`` calculator.

The result is ``{"peaks": {device id: {"result", "duration_left", "updated", "run", "predict", "predict_prev"}}}``. A device appears after its first good
reading; ``updated`` is False when the latest tick had no usable reading and the values are the previous ones."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

# OWN MODULES
from core import AppContext

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore
from .quarterpeak import QuarterPeak


# =============================================================================
# DEVICE RECORD
# =============================================================================
@dataclass
class _Device:
  """The tracker, output entities and data state of one device.

  Attributes:
    peak: The quarter-peak tracker of the device.
    outputs: The output entities by key.
    has_data: True once the device has had a good reading."""

  peak: QuarterPeak
  outputs: dict[str, str]
  has_data: bool = False


# =============================================================================
# PEAK PREDICT CALCULATOR CLASS
# =============================================================================
class QuarterpeakPredict(Rule):
  """Predict the quarter peak per device from the measurements.

  Attributes:
    _OPTIONS: Option keys the rule accepts.
    _OUTPUTS: Keys of the output entities that every device must configure.
    _SOURCES: Source keys of a device, with the default datasource field of each; ``time`` is the current time.
    _devices: Internal. The tracker, outputs and data state of each device, by device id."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class-level constants
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  _OPTIONS: ClassVar[frozenset[str]] = frozenset({"devices"})
  _OUTPUTS: ClassVar[tuple[str, ...]] = ("run", "predict", "predict_prev")
  _SOURCES: ClassVar[dict[str, str]] = {"energy": "energy_in", "power": "power_in", "tstamp": "time"}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule and one ``QuarterPeak`` per device.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: An option is missing or invalid."""
    super().__init__(config, tick_seconds, model, ctx, store)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.config.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    devices = self._options.get("devices")
    if not isinstance(devices, dict) or not devices:
      raise ValueError("; ".join([*problems, f"{where}.options.devices: required mapping of device id to settings"]))
    self._devices: dict[str, _Device] = {}
    for device, raw in devices.items():
      device = str(device)
      try:
        self._devices[device] = self._make_device(device, raw)
      except ValueError as error:
        problems.append(f"{where}.options.devices.{device}: {error}")
    if problems:
      raise ValueError("; ".join(problems))

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Main execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _run(self, state: PipelineState) -> None:
    """Update every tracker from the measurements and store the results.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: The measurements have no current result."""
    # One input, so the list holds one value; the call stops the tick silently when it is missing.
    (measured,) = self._read_inputs_or_stop(self.config.input[0])
    now = int(self._at)
    peaks = {}
    for device, item in self._devices.items():
      updated = item.peak.update(now, measured["values"].get(device, {}))
      item.has_data = item.has_data or updated
      if item.has_data:
        peaks[device] = {"result": item.peak.result(), "duration_left": item.peak.duration_left, "updated": updated, **item.outputs}
    if peaks:
      self._store_result({"peaks": peaks})

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helpers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _make_device(self, device: str, raw: Any) -> _Device:
    """Return the tracker and the output entities of one device.

    Args:
      device: Device id of the topology.
      raw: The settings of the device from the options.

    Returns:
      The device record with its tracker and output entities.

    Raises:
      ValueError: The device or one of its settings is not valid."""
    if device not in self._model.devices:
      raise ValueError("not a device of the topology")
    if not isinstance(raw, dict):
      raise ValueError("must be a mapping")
    unknown = sorted(str(key) for key in raw if key not in (*self._OUTPUTS, "power_mean", *self._SOURCES))
    if unknown:
      raise ValueError(f"unknown keys {', '.join(unknown)}")
    outputs: dict[str, str] = {}
    for key in self._OUTPUTS:
      value = raw.get(key)
      if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key}: required entity")
      outputs[key] = value.strip()
    if "power_mean" in raw:
      if not isinstance(raw["power_mean"], str) or not raw["power_mean"].strip():
        raise ValueError("power_mean: must be an entity")
      outputs["power_mean"] = raw["power_mean"].strip()
    keys: dict[str, str] = {}
    for name, default in self._SOURCES.items():
      text = str(raw.get(name, default)).strip()
      if not (name == "tstamp" and text == "time") and text not in self._model.devices[device]["data"]:
        raise ValueError(f"{name}: {text} is not in the datasource")
      keys[name] = text
    peak = QuarterPeak(keys["power"], keys["energy"], keys["tstamp"], outputs["run"], outputs["predict"], outputs["predict_prev"])
    return _Device(peak, outputs)
