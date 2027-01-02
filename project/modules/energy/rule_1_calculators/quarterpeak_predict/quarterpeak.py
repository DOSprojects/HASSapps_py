"""Quarterpeak: quarter-hour peak tracking and prediction.

The grid operator bills on the highest average power over any quarter hour.

Public API:

  - ``QuarterPeak``: follows the energy used since the quarter started and the elapsed time,
    and derives the running average power and a prediction for the full quarter:

    - ``update(now, values)``: update quarter energy, elapsed mean power, predictions, and the 30-second slots
    - ``result()``: the current peak values as an immutable copy; later updates do not change it
  - ``PeakResult``: an immutable copy of the values, published to the configured output entities by the caller.

Behavior:

  - At the quarter boundary ``QuarterPeak`` keeps the finished values as the previous quarter and starts over.
  - ``slot_current`` holds, per 30-second slot, the energy of that slot divided by the quarter length (0.25 h),
    so the slots add up to the quarter average so far: zero at the start and the quarter peak at the end.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from dataclasses import dataclass, field


# =============================================================================
# CLASSES
# =============================================================================
@dataclass(frozen=True)
class PeakResult:
  """Immutable snapshot of one device's quarter-hour peak calculations.

  Attributes:
    energy_run: Energy accumulated since the quarter began, in kWh.
    power_mean: Mean power since the quarter began, in kW.
    predict: Prediction based on current power, in kW.
    predict_lin: Prediction based on mean power, in kW.
    predict_alt: Prediction based on the larger of current and mean power, in kW.
    prev_predict: Final current-power prediction from the previous quarter, in kW.
    prev_lin: Final mean-power prediction from the previous quarter, in kW.
    prev_alt: Final alternate prediction from the previous quarter, in kW.
    idx: Index of the latest 30-second slot.
    slot_current: Per 30-second slot, the energy used in that slot as power over the full quarter, in kW.
      The slots add up to the quarter average so far: zero at the start, the quarter peak at the end.
    slot_predict: Per 30-second slot, the current-power prediction of the quarter average at that moment, in kW.
  """

  energy_run: float
  power_mean: float
  predict: float
  predict_lin: float
  predict_alt: float
  prev_predict: float
  prev_lin: float
  prev_alt: float
  idx: int
  slot_current: tuple[float, ...]
  slot_predict: tuple[float, ...]


@dataclass
class QuarterPeak:
  """Track quarter-hour energy usage and predict the completed quarter peak.

  Attributes:
    inp_power: Metric key for the instantaneous power reading.
    inp_energy: Metric key for the cumulative energy reading, in kWh.
    inp_timestamp: Metric key for the reading timestamp, or ``time`` for the current time.
    out_run: Output entity for running energy.
    out_predict: Output entity for the current prediction.
    out_predict_prev: Output entity for the previous quarter prediction.
    idx: Index of the latest 30-second slot.
    quarter_start: Unix timestamp of the current quarter start.
    duration_left: Seconds remaining in the current quarter.
    sensor_start: Reading timestamp at the quarter start.
    energy_start: Energy-counter value at the quarter start, in kWh.
    energy_run: Energy accumulated in the current quarter, in kWh.
    energy_prev_run: Energy accumulated in the previous quarter, in kWh.
    power_mean: Mean current-quarter power, in kW.
    power_pred_lin: Prediction based on mean power, in kW.
    power_pred_pwr: Prediction based on current power, in kW.
    power_pred_alt: Prediction based on the larger current or mean power, in kW.
    power_prev_pred_lin: Previous quarter's final mean-power prediction, in kW.
    power_prev_pred_pwr: Previous quarter's final current-power prediction, in kW.
    power_prev_pred_alt: Previous quarter's final alternate prediction, in kW.
    power_slot_current: Per 30-second slot, the energy used in that slot as power over the full quarter, in kW.
    power_slot_predict: Per 30-second slot, the current-power prediction at that moment, in kW.
    energy_slot_start: Energy accumulated in the current quarter when the current slot began, in kWh.
  """

  inp_power: str
  inp_energy: str
  inp_timestamp: str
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
  power_slot_current: list[float] = field(default_factory=lambda: [0.0] * 30)
  power_slot_predict: list[float] = field(default_factory=lambda: [0.0] * 30)
  energy_slot_start: float = 0.0

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def update(self, now: int, values: dict[str, float]) -> bool:
    """Update quarter energy, elapsed mean power, predictions, and 30-second history.

    Args:
      now: Current Unix timestamp in seconds.
      values: Current readings keyed by registered metric name.

    Returns:
      True when a usable energy and timestamp reading updated the tracker; otherwise False.
    """
    if self.inp_energy not in values:
      return False
    sample_ts = now if self.inp_timestamp == "time" else values.get(self.inp_timestamp)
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
      self.power_slot_predict = [0.0] * 30
      self.idx = 0
    if new_quarter or energy < self.energy_start:
      self.energy_start = energy
      self.sensor_start = int(sample_ts)
      self.energy_run = self.power_mean = 0.0
      self.energy_slot_start = 0.0
      self.power_slot_current = [0.0] * 30
      self.power_pred_lin = self.power_pred_pwr = self.power_pred_alt = 0.0
      return True
    previous_run = self.energy_run
    elapsed = int(sample_ts) - self.sensor_start
    self.energy_run = energy - self.energy_start
    self.power_mean = self.energy_run * 3600 / elapsed if elapsed > 0 else 0.0
    left_hours = self.duration_left / 3600
    self.power_pred_lin = round((self.energy_run + self.power_mean * left_hours) / 0.25, 3)
    self.power_pred_pwr = round((self.energy_run + power * left_hours) / 0.25, 3)
    self.power_pred_alt = round((self.energy_run + max(power, self.power_mean) * left_hours) / 0.25, 3)
    index = min(29, into // 30)
    if index > self.idx:
      # The finished slot keeps its value; energy of skipped slots counts in the slot that is reached.
      self.energy_slot_start = previous_run
    if index > self.idx + 1:
      self.power_slot_predict[self.idx + 1 : index] = [self.power_slot_predict[self.idx]] * (index - self.idx - 1)
    self.power_slot_current[index] = (self.energy_run - self.energy_slot_start) / 0.25
    self.power_slot_predict[index] = self.power_pred_pwr
    self.idx = index
    return True

  def result(self) -> PeakResult:
    """Return the current peak values as an immutable copy; later updates do not change it.

    Returns:
      PeakResult: Snapshot of the current peak values.
    """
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
      tuple(self.power_slot_current),
      tuple(self.power_slot_predict),
    )
