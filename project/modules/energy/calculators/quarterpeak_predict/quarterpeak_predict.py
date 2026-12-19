"""Calculator ``quarterpeak_predict``: follow the quarter-hour peak of the configured devices.

Options: ``devices``, a mapping of device id to ``run``, ``predict`` and ``predict_prev`` (the output entities that an actor publishes), optionally
``power_mean`` (output entity), and optionally ``energy`` and ``power`` (datasource fields, default ``energy_in`` and ``power_in``) and ``tstamp`` (a
datasource field, default ``time`` for the current time). Its one input is the ``measurements`` calculator.

The result is ``{"peaks": {device id: {"result", "duration_left", "fresh", "run", "predict", "predict_prev"}}}``. A device appears after its first good
reading; ``fresh`` is False when the latest tick had no usable reading and the values are the previous ones."""

from __future__ import annotations

from typing import Any

from ...rule import Rule
from .quarterpeak import QuarterPeak

OUTPUTS = ("run", "predict", "predict_prev")
SOURCES = {"energy": "energy_in", "power": "power_in", "tstamp": "time"}


class QuarterpeakPredict(Rule):
  """Predict the quarter peak per device from the measurements."""

  OPTIONS = frozenset({"devices"})

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule and one ``QuarterPeak`` per device.

    Raises:
      ValueError: An option is missing or invalid."""
    super().__init__(*args, **kwargs)
    where = f"calculators.{self.name}"
    problems: list[str] = []
    if len(self.spec.input) != 1:
      problems.append(f"{where}.input: needs exactly one input, the measurements")
    devices = self.options.get("devices")
    if not isinstance(devices, dict) or not devices:
      raise ValueError("; ".join([*problems, f"{where}.options.devices: required mapping of device id to settings"]))
    self.peaks: dict[str, QuarterPeak] = {}
    self.outputs: dict[str, dict[str, str]] = {}
    self.seen: set[str] = set()
    for device, raw in devices.items():
      device = str(device)
      try:
        self.peaks[device], self.outputs[device] = self._build(device, raw)
      except ValueError as error:
        problems.append(f"{where}.options.devices.{device}: {error}")
    if problems:
      raise ValueError("; ".join(problems))

  def _build(self, device: str, raw: Any) -> tuple[QuarterPeak, dict[str, str]]:
    """Return the tracker and the output entities of one device."""
    if device not in self.model.devices:
      raise ValueError("not a device of the topology")
    if not isinstance(raw, dict):
      raise ValueError("must be a mapping")
    unknown = sorted(str(key) for key in raw if key not in (*OUTPUTS, "power_mean", *SOURCES))
    if unknown:
      raise ValueError(f"unknown keys {', '.join(unknown)}")
    outputs: dict[str, str] = {}
    for key in OUTPUTS:
      value = raw.get(key)
      if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key}: required entity")
      outputs[key] = value.strip()
    if "power_mean" in raw:
      if not isinstance(raw["power_mean"], str) or not raw["power_mean"].strip():
        raise ValueError("power_mean: must be an entity")
      outputs["power_mean"] = raw["power_mean"].strip()
    keys = {name: self._source(device, name, raw.get(name, default)) for name, default in SOURCES.items()}
    return QuarterPeak(keys["power"], keys["energy"], keys["tstamp"], outputs["run"], outputs["predict"], outputs["predict_prev"]), outputs

  def _source(self, device: str, name: str, value: Any) -> str:
    """Return a source: ``time`` for the timestamp, otherwise a datasource field of the device."""
    text = str(value).strip()
    if name == "tstamp" and text == "time":
      return "time"
    if text not in self.model.devices[device]["data"]:
      raise ValueError(f"{name}: {text} is not in the datasource")
    return text

  def on_tick(self, data: dict[str, Any]) -> None:
    """Update every tracker from the measurements and store the results."""
    measured = self.read(self.spec.input[0])
    if measured is None:
      return
    now = int(data["at"])
    fresh = {device: peak.update(now, measured["values"].get(device, {})) for device, peak in self.peaks.items()}
    self.seen.update(device for device, ok in fresh.items() if ok)
    peaks = {}
    for device in self.seen:
      peak = self.peaks[device]
      peaks[device] = {"result": peak.result(), "duration_left": peak.duration_left, "fresh": fresh[device], **self.outputs[device]}
    if peaks:
      self.put({"peaks": peaks})
