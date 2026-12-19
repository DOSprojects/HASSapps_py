"""Quarter-hour peak tracking and prediction.

The grid operator bills on the highest average power over any quarter hour. ``QuarterPeak`` follows the energy used since the
quarter started and the elapsed time, and derives the running average power and a prediction for the full quarter. At the quarter
boundary it keeps the finished values as the previous quarter and starts over. ``PeakResult`` is an immutable copy of the values,
published to the configured output entities by the caller."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class PeakResult:
  """Immutable quarter-hour peak values of one device.

  Attributes:
    energy_run: Energy used since the quarter started, in kWh.
    power_mean: Mean power since the quarter started, in kW.
    predict: Predicted quarter power from the current power, in kW.
    predict_lin: Predicted quarter power from the mean power, in kW.
    predict_alt: Predicted quarter power from the larger of current and mean power, in kW.
    prev_predict: Final ``predict`` of the previous quarter, in kW.
    prev_lin: Final ``predict_lin`` of the previous quarter, in kW.
    prev_alt: Final ``predict_alt`` of the previous quarter, in kW.
    idx: Index of the latest 30 second slot with history.
    history_mean: Mean power per 30 second slot.
    history_pred: Predicted power per 30 second slot."""

  energy_run: float
  power_mean: float
  predict: float
  predict_lin: float
  predict_alt: float
  prev_predict: float
  prev_lin: float
  prev_alt: float
  idx: int
  history_mean: tuple[float, ...]
  history_pred: tuple[float, ...]


@dataclass
class QuarterPeak:
  """Track quarter-hour energy usage and predict the completed quarter peak.

  Attributes:
    inp_power: Metric key of the power reading.
    inp_energy: Metric key of the energy counter.
    inp_tstamp: Metric key of the reading timestamp, or ``time`` for the current time.
    out_run: Output entity of the running energy.
    out_predict: Output entity of the prediction.
    out_predict_prev: Output entity of the previous quarter prediction.
    idx: Index of the latest 30 second slot with history.
    quarter_start: Unix timestamp of the quarter start.
    duration_left: Seconds left in the quarter.
    sensor_start: Reading timestamp at the start of the quarter.
    energy_start: Energy counter at the start of the quarter.
    energy_run: Energy used since the quarter started.
    energy_prev_run: Energy used in the previous quarter.
    power_mean: Mean power since the quarter started.
    power_pred_lin: Prediction from the mean power.
    power_pred_pwr: Prediction from the current power.
    power_pred_alt: Prediction from the larger of current and mean power.
    power_prev_pred_lin: Final ``power_pred_lin`` of the previous quarter.
    power_prev_pred_pwr: Final ``power_pred_pwr`` of the previous quarter.
    power_prev_pred_alt: Final ``power_pred_alt`` of the previous quarter.
    power_history_mean: Mean power per 30 second slot.
    power_history_pred: Predicted power per 30 second slot."""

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
    """Update the running energy, mean power and predictions of the current quarter.

    Args:
      now (int): Current Unix timestamp in seconds.
      values (dict[str, float]): Current readings keyed by registered metric name.

    Returns:
      bool: False when the energy or timestamp reading is missing and nothing changed, otherwise True."""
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

  def result(self) -> PeakResult:
    """Return the current peak values as an immutable copy; later updates do not change it."""
    return PeakResult(
      self.energy_run,
      self.power_mean,
      self.power_pred_pwr,
      self.power_pred_lin,
      self.power_pred_alt,
      self.power_prev_pred_pwr,
      self.power_prev_pred_lin,
      self.power_prev_pred_alt,
      self.idx,
      tuple(self.power_history_mean),
      tuple(self.power_history_pred),
    )
