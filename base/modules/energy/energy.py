"""Model energy settings, topology metrics, and quarter-hour peak prediction.

The module converts configured sensor sources and formulas into telemetry, summaries, and control predictions."""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class BalanceMode(StrEnum):
  """Enumerate the supported energy balancing modes."""

  MANUAL_IDLE = "manual_idle"
  ONLY_SOLAR = "only_solar"
  NIGHT_TARIFF_BOOST = "night_tariff_boost"
  QUARTER_PEAK_MAX_DEFAULT = "quarter_peak_max_default"
  QUARTER_PEAK_TARGET = "quarter_peak_target"
  QUARTER_PEAK_PRESET = "quarter_peak_preset"


class BalancePolicy(StrEnum):
  """Enumerate the priorities used when balancing energy demand."""

  SAFETY_PEAK_FIRST = "safety_peak_first"
  TARIFF_FIRST = "tariff_first"
  SOLAR_FIRST = "solar_first"


@dataclass
class Settings:
  """Store mutable energy balancing settings.

  Attributes:
    enabled: Configuration or runtime value retained by this processor.
    hold: Configuration or runtime value retained by this processor.
    mode: Configuration or runtime value retained by this processor.
    policy: Configuration or runtime value retained by this processor.
    peak_preset: Configuration or runtime value retained by this processor."""

  enabled: bool = True
  hold: bool = False
  mode: BalanceMode = BalanceMode.MANUAL_IDLE
  policy: BalancePolicy = BalancePolicy.SAFETY_PEAK_FIRST
  peak_preset: float = 2.5


def apply(settings: Settings, key: str, raw: Any) -> Settings:
  """Apply one raw setting value to a Settings object.

  The key must name a supported setting; booleans accept on/off or true/false and peak presets are clamped at zero.

    Args:
      settings (Settings): Input value supplied to the apply processor.
      key (str): Metric or mapping key.
      raw (Any): Raw setting value before validation and conversion.

    Returns:
      Settings: The key must name a supported setting; booleans accept on/off or true/false and peak presets are clamped at zero.

    Raises:
      ValueError: The setting key or value is invalid."""
  if key not in {"enabled", "hold", "mode", "policy", "peak_preset"}:
    raise ValueError(f"Unknown setting: {key}")
  text = str(raw).strip().lower()
  if key in {"enabled", "hold"}:
    if text not in {"on", "off", "true", "false"}:
      raise ValueError(f"Not a boolean: {raw}")
    setattr(settings, key, text in {"on", "true"})
  elif key == "mode":
    settings.mode = BalanceMode(text)
  elif key == "policy":
    settings.policy = BalancePolicy(text)
  else:
    settings.peak_preset = max(0.0, float(text))
  return settings


def command_for_entity(entity: Any) -> Command | None:
  """Find the command definition for an entity identifier.

  Returns None when no configured command has the requested entity ID.

    Args:
      entity (Any): Home Assistant entity identifier to inspect.

    Returns:
      Command | None: Returns None when no configured command has the requested entity ID."""
  return next((command for command in COMMANDS if command.entity_id == entity), None)


@dataclass(frozen=True)
class Command:
  """Describe a Home Assistant command entity and its initial attributes.

  Attributes:
    key: Configuration or runtime value retained by this processor.
    entity_id: Configuration or runtime value retained by this processor.
    attributes: Configuration or runtime value retained by this processor."""

  key: str
  entity_id: str
  attributes: dict[str, Any]


# =============================================================================
# GLOBALS
# =============================================================================
COMMANDS = [
  Command("enabled", "input_boolean.energy_ms_balance_enabled", {"icon": "mdi:toggle-switch", "initial": True}),
  Command("hold", "input_boolean.energy_ms_balance_hold", {"icon": "mdi:pause-circle", "initial": False}),
  Command("mode", "input_select.energy_ms_balance_mode", {"icon": "mdi:shape-outline", "options": [mode.value for mode in BalanceMode], "initial": "manual_idle"}),
  Command(
    "policy",
    "input_select.energy_ms_balance_policy",
    {"icon": "mdi:sort", "options": [policy.value for policy in BalancePolicy], "initial": "safety_peak_first"},
  ),
  Command("peak_preset", "input_number.energy_ms_peak_preset_kw", {"icon": "mdi:gauge", "min": 0, "max": 10, "step": 0.1, "initial": 2.5, "unit_of_measurement": "kW"}),
]


# =============================================================================
# PEAK TRACKING
# =============================================================================
@dataclass
class QuarterPeak:
  """Track quarter-hour energy usage and predict the completed quarter peak.

  Attributes:
    inp_power: Configuration or runtime value retained by this processor.
    inp_energy: Configuration or runtime value retained by this processor.
    inp_tstamp: Configuration or runtime value retained by this processor.
    out_run: Configuration or runtime value retained by this processor.
    out_predict: Configuration or runtime value retained by this processor.
    out_predict_prev: Configuration or runtime value retained by this processor.
    idx: Configuration or runtime value retained by this processor.
    quarter_start: Configuration or runtime value retained by this processor.
    duration_left: Configuration or runtime value retained by this processor.
    sensor_start: Configuration or runtime value retained by this processor.
    energy_start: Configuration or runtime value retained by this processor.
    energy_run: Configuration or runtime value retained by this processor.
    energy_prev_run: Configuration or runtime value retained by this processor.
    power_mean: Configuration or runtime value retained by this processor.
    power_pred_lin: Configuration or runtime value retained by this processor.
    power_pred_pwr: Configuration or runtime value retained by this processor.
    power_pred_alt: Configuration or runtime value retained by this processor.
    power_prev_pred_lin: Configuration or runtime value retained by this processor.
    power_prev_pred_pwr: Configuration or runtime value retained by this processor.
    power_prev_pred_alt: Configuration or runtime value retained by this processor.
    power_history_mean: Configuration or runtime value retained by this processor.
    power_history_pred: Configuration or runtime value retained by this processor."""

  inp_power: str
  inp_energy: str
  inp_tstamp: str
  out_run: str
  out_predict: str
  out_predict_prev: str
  idx: int = 0
  quarter_start: int = 0
  duration_left: int = 0
  sensor_start: int = 0
  energy_start: float = 0.0
  energy_run: float = 0.0
  energy_prev_run: float = 0.0
  power_mean: float = 0.0
  power_pred_lin: float = 0.0
  power_pred_pwr: float = 0.0
  power_pred_alt: float = 0.0
  power_prev_pred_lin: float = 0.0
  power_prev_pred_pwr: float = 0.0
  power_prev_pred_alt: float = 0.0
  power_history_mean: list[float] = field(default_factory=lambda: [0.0] * 30)
  power_history_pred: list[float] = field(default_factory=lambda: [0.0] * 30)

  def update(self, now: int, values: dict[str, float]) -> bool:
    """Update the debounced switch state from a trigger and timestamp.

    Reads the trigger and elapsed timestamp, then writes and returns the current output state.

      Args:
        now (int): Current Unix timestamp in seconds.
        values (dict[str, float]): Current sensor readings keyed by registered metric name.

      Returns:
        bool: Reads the trigger and elapsed timestamp, then writes and returns the current output state."""
    if self.inp_energy not in values:
      return False
    sample_ts = now if self.inp_tstamp == "time" else values.get(self.inp_tstamp)
    if sample_ts is None:
      return False
    energy = float(values[self.inp_energy])
    power = float(values.get(self.inp_power, 0.0))
    start = now // 900 * 900
    into = now - start
    self.duration_left = 900 - into
    new_quarter = self.quarter_start != start
    if new_quarter:
      self.energy_prev_run = self.energy_run
      self.power_prev_pred_lin = self.power_pred_lin
      self.power_prev_pred_pwr = self.power_pred_pwr
      self.power_prev_pred_alt = self.power_pred_alt
      self.quarter_start = start
      self.power_history_mean = [0.0] * 30
      self.power_history_pred = [0.0] * 30
      self.idx = 0
    if new_quarter or energy < self.energy_start:
      self.energy_start = energy
      self.sensor_start = int(sample_ts)
      self.energy_run = self.power_mean = 0.0
      self.power_pred_lin = self.power_pred_pwr = self.power_pred_alt = 0.0
      return True
    elapsed = int(sample_ts) - self.sensor_start
    self.energy_run = energy - self.energy_start
    self.power_mean = self.energy_run * 3600 / elapsed if elapsed > 0 else 0.0
    left_hours = self.duration_left / 3600
    self.power_pred_lin = round((self.energy_run + self.power_mean * left_hours) / 0.25, 3)
    self.power_pred_pwr = round((self.energy_run + power * left_hours) / 0.25, 3)
    self.power_pred_alt = round((self.energy_run + max(power, self.power_mean) * left_hours) / 0.25, 3)
    index = min(29, into // 30)
    if index > self.idx + 1:
      self.power_history_mean[self.idx + 1 : index] = [self.power_history_mean[self.idx]] * (index - self.idx - 1)
      self.power_history_pred[self.idx + 1 : index] = [self.power_history_pred[self.idx]] * (index - self.idx - 1)
    self.power_history_mean[index] = self.power_mean
    self.power_history_pred[index] = self.power_pred_pwr
    self.idx = index
    return True


class MetricSnapshot:
  """Resolve sensor values and dependent formulas with per-key caching."""

  def __init__(self, sensors: dict[str, str], formulas: dict[str, str], read: Callable[[str], float | None]) -> None:
    """Initialize metric resolution or topology state.

    Stores the supplied configuration and prepares caches or registered sensor sources.

      Args:
        sensors (dict[str, str]): Mapping of metric names to sensor entity IDs.
        formulas (dict[str, str]): Mapping of metric names to arithmetic formulas.
        read (Callable[[str], float | None]): Callable that reads a sensor entity and returns a number or None."""
    self.sensors = sensors
    self.formulas = formulas
    self.read = read
    self.cache: dict[str, float | None] = {}

  def get(self, key: str, default: float = 0.0) -> float:
    """Return a resolved metric value or a default when it is unavailable.

    Resolves formulas recursively and caches the result for subsequent lookups.

      Args:
        key (str): Metric or mapping key.
        default (float): Fallback number returned when a metric is unavailable.

      Returns:
        float: Resolves formulas recursively and caches the result for subsequent lookups."""
    value = self._resolve(key, [])
    return default if value is None else value

  def __contains__(self, key: str) -> bool:
    """Report whether a metric resolves to a numeric value.

    Resolves the named sensor or formula without exposing the cached value.

      Args:
        key (str): Metric or mapping key.

      Returns:
        bool: Resolves the named sensor or formula without exposing the cached value."""
    return self._resolve(key, []) is not None

  def _resolve(self, key: str, stack: list[str]) -> float | None:
    """Resolve one sensor or formula while detecting circular references.

    Reads sensor values through the configured reader and evaluates dependent formulas.

      Args:
        key (str): Metric or mapping key.
        stack (list[str]): Formula names currently being resolved.

      Returns:
        float | None: Reads sensor values through the configured reader and evaluates dependent formulas.

      Raises:
        ValueError: A formula refers to itself through a circular dependency."""
    if key in self.cache:
      return self.cache[key]
    if key in stack:
      raise ValueError(f"Circular formula at {key}")
    if key in self.formulas:
      value = _evaluate(self.formulas[key], lambda name: self._resolve(name, [*stack, key]))
    elif key in self.sensors:
      value = self.read(self.sensors[key])
    else:
      value = None
    self.cache[key] = value
    return value


def snapshot(sensors: dict[str, str], formulas: dict[str, str], read: Callable[[str], float | None]) -> MetricSnapshot:
  """Create a cached metric snapshot resolver.

  The resolver reads sensor entity IDs through the supplied callback and evaluates configured formulas.

    Args:
      sensors (dict[str, str]): Mapping of metric names to sensor entity IDs.
      formulas (dict[str, str]): Mapping of metric names to arithmetic formulas.
      read (Callable[[str], float | None]): Callable that reads a sensor entity and returns a number or None.

    Returns:
      MetricSnapshot: The resolver reads sensor entity IDs through the supplied callback and evaluates configured formulas."""
  return MetricSnapshot(sensors, formulas, read)


class EnergyModel:
  """Build energy topology metadata and expose telemetry and summaries."""

  def __init__(self, topology: dict[str, Any]) -> None:
    """Initialize metric resolution or topology state.

    Stores the supplied configuration and prepares caches or registered sensor sources.

      Args:
        topology (dict[str, Any]): Configured energy device topology."""
    self.sensors: dict[str, str] = {}
    self.formulas: dict[str, str] = {}
    self.peaks: dict[str, QuarterPeak] = {}
    self.devices: dict[str, dict[str, Any]] = {}
    for kind, nodes in topology.items():
      if not isinstance(nodes, dict):
        continue
      for owner, raw in nodes.items():
        config = dict(raw)
        data = {str(name): self._register(str(owner), str(name), value) for name, value in config.get("datasource", {}).items()}
        self.devices[str(owner)] = {"kind": str(kind), "data": data}
        qpeak = config.get("qpeak")
        if not isinstance(qpeak, dict):
          continue
        power_name = qpeak.get("power", data.get("power_in", ""))
        energy_name = qpeak.get("energy", data.get("energy_in", ""))
        power_key = data.get(str(power_name), self._register(str(owner), "qpeak_power", power_name))
        energy_key = data.get(str(energy_name), self._register(str(owner), "qpeak_energy", energy_name))
        tstamp = qpeak.get("tstamp", "time")
        time_key = "time" if tstamp == "time" else self._register(str(owner), "qpeak_tstamp", tstamp)
        peak_id = "home" if str(owner) == "total" else str(owner)
        self.peaks[peak_id] = QuarterPeak(power_key, energy_key, time_key, str(qpeak.get("run", "")), str(qpeak.get("predict", "")), str(qpeak.get("predict_prev", "")))

  def _register(self, owner: str, name: str, value: Any) -> str:
    """Register a topology source as a sensor or normalized formula key.

    Formula references are rewritten to the internal owner_I_name key format.

      Args:
        owner (str): Topology owner name.
        name (str): Field name within a topology owner.
        value (Any): Configured source value or input override.

      Returns:
        str: Formula references are rewritten to the internal owner_I_name key format."""
    key = f"{owner}_I_{name}"
    text = str(value).strip()
    if text.startswith("="):
      self.formulas[key] = re.sub(r"\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b", r"\1_I_\2", text[1:].strip())
    else:
      self.sensors[key] = text
    return key

  def telemetry(self, values: dict[str, float]) -> dict[str, dict[str, float]]:
    """Return only telemetry values present in the supplied readings.

    Reads registered device data keys and writes a device-to-reading mapping.

      Args:
        values (dict[str, float]): Current sensor readings keyed by registered metric name.

      Returns:
        dict[str, dict[str, float]]: Reads registered device data keys and writes a device-to-reading mapping."""
    result: dict[str, dict[str, float]] = {}
    for device, config in self.devices.items():
      reading = {name: values[key] for name, key in config["data"].items() if key in values}
      if reading:
        result[device] = reading
    return result

  def summary(self, values: dict[str, float]) -> dict[str, dict[str, float]]:
    """Return a complete device summary with zeroes for missing readings.

    Reads registered device data keys and writes one entry for every configured device field.

      Args:
        values (dict[str, float]): Current sensor readings keyed by registered metric name.

      Returns:
        dict[str, dict[str, float]]: Reads registered device data keys and writes one entry for every configured device field."""
    return {device: {name: values.get(key, 0.0) for name, key in config["data"].items()} for device, config in self.devices.items()}


def read_number(client: Any, entity: str) -> float | None:
  """Read a Home Assistant state as a number or timestamp.

  Maps on and off to 1.0 and 0.0, parses numeric strings, then ISO timestamps; returns None for missing or unparseable states.

    Args:
      client (Any): Client exposing Home Assistant state values.
      entity (str): Home Assistant entity identifier to inspect.

    Returns:
      float | None: Maps on and off to 1.0 and 0.0, parses numeric strings, then ISO timestamps; returns None for missing or unparseable states."""
  state = client.get_state(entity)
  if state is None:
    return None
  raw = str(state.get("state", ""))
  if raw == "on":
    return 1.0
  if raw == "off":
    return 0.0
  try:
    return float(raw)
  except ValueError:
    try:
      return __import__("datetime").datetime.fromisoformat(raw).timestamp()
    except ValueError:
      return None


def _evaluate(expression: str, resolve: Callable[[str], float | None]) -> float:
  """Evaluate a restricted arithmetic metric expression.

  Resolves names through the callback and supports numeric constants and addition, subtraction, multiplication, and division.

    Args:
      expression (str): Arithmetic expression containing metric names and numeric operators.
      resolve (Callable[[str], float | None]): Callback that resolves a metric name to a numeric value.

    Returns:
      float: Resolves names through the callback and supports numeric constants and addition, subtraction, multiplication, and division.

    Raises:
      ValueError: The expression contains an unsupported construct or missing metric."""
  expression = expression.removeprefix("=").strip()

  def visit(node: ast.AST) -> float:
    """Evaluate one AST node in the restricted metric expression.

    Reads names through the enclosing resolver and recursively computes supported arithmetic nodes.

      Args:
        node (ast.AST): AST node from the restricted formula expression.

      Returns:
        float: Reads names through the enclosing resolver and recursively computes supported arithmetic nodes.

      Raises:
        ValueError: The node is not an allowed expression."""
    if isinstance(node, ast.Expression):
      return visit(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
      return float(node.value)
    if isinstance(node, ast.Name):
      value = resolve(node.id)
      if value is None:
        raise ValueError(f"Missing metric: {node.id}")
      return value
    if isinstance(node, ast.BinOp) and type(node.op) in (ast.Add, ast.Sub, ast.Mult, ast.Div):
      left, right = visit(node.left), visit(node.right)
      if isinstance(node.op, ast.Add):
        return left + right
      if isinstance(node.op, ast.Sub):
        return left - right
      if isinstance(node.op, ast.Mult):
        return left * right
      return left / right
    raise ValueError(f"Unsupported formula: {expression}")

  return visit(ast.parse(expression, mode="eval"))
