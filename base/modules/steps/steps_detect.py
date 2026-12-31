"""Steps detect: stateful peak and outlier detectors.

Each detector keeps its own history of recent values and writes 1, -1 or 0 to ``PipelineState.data``.

Public API:

  - ``PeakDetectD``, ``OutlierDetectM``, ``OutlierDetectZ``: the detector processors; call them with the pipeline state
  - ``peak_detect_d(*, value=None, v_size=2, d_size=2, stop_type=StopType.ERROR)``: detect turning points from rolling value and derivative totals; 1 is a
    maximum, -1 a minimum
  - ``outlier_detect_m(*, size=20, factor=3.5, value=None, stop_type=StopType.ERROR)``: flag a value that exceeds the moving mean by more than ``factor`` times the
    absolute mean; writes 1 or 0
  - ``outlier_detect_z(*, size=20, threshold=3.5, influence=0.5, epsilon=0.001, value=None, stop_type=StopType.ERROR)``: flag a value more than ``threshold``
    standard deviations above (1) or below (-1) the moving mean

Behavior:

  - A detector reads its fixed ``input`` (the ``value`` argument) when one is configured and ``state.data`` otherwise.
  - A missing or non-numeric input raises ``PipelineStop`` with ``stop_type``; a window size below one raises ``ValueError``.
  - The first value fills the windows, so the start is not flagged.
  - ``outlier_detect_z`` lets an outlier enter the window only partly, weighted by ``influence``, and limits the deviation from below by ``epsilon``, so a flat
    signal does not flag every change.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from dataclasses import dataclass, field

# OWN MODULES
from .steps_base import PipelineState, StopType
from .steps_common import get_number


# =============================================================================
# PEAK AND OUTLIER DETECTION
# =============================================================================
@dataclass
class PeakDetectD:
  """Detect turning points of the signal from rolling value and derivative totals.

  Writes 1 when the derivative total turns from positive to negative (a maximum), -1 when it turns from negative to positive (a minimum), otherwise 0. The first
  value fills both windows, so the start does not count as a change.

  Attributes:
    v_size: Number of values in the value window.
    d_size: Number of derivatives in the derivative window.
    stop_type: Stop type raised when the input is missing or not numeric.
    input: Fixed input used instead of state.data when set.
    values: Ring buffer holding the value window.
    derivatives: Ring buffer holding the derivative window.
    v_pos: Index in the value ring buffer that the next value replaces.
    d_pos: Index in the derivative ring buffer that the next derivative replaces.
    value_total: Sum of the value window.
    derivative_total: Sum of the derivative window.
    previous_value_total: Value total at the previous input.
    previous_derivative_total: Derivative total at the previous input.
    primed: Whether the windows have been filled with the first value.
  """

  v_size: int = 2
  d_size: int = 2
  stop_type: StopType = StopType.ERROR
  input: float | None = None
  values: list[float] = field(init=False)
  derivatives: list[float] = field(init=False)
  v_pos: int = 0
  d_pos: int = 0
  value_total: float = 0.0
  derivative_total: float = 0.0
  previous_value_total: float = 0.0
  previous_derivative_total: float = 0.0
  primed: bool = False

  def __post_init__(self) -> None:
    """Allocate the ring buffers.

    Raises:
      ValueError: A window size is less than one.
    """
    if self.v_size < 1 or self.d_size < 1:
      raise ValueError("window sizes must be positive")
    self.values, self.derivatives = [0.0] * self.v_size, [0.0] * self.d_size

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Add the input to the windows and write 1, -1 or 0 to state.data.

    Args:
      state: Pipeline state whose data is read and replaced.
      stop_type: Overrides the configured stop type.

    Raises:
      PipelineStop: The input is missing or not numeric.
    """
    value = get_number(self, state, "Peak detector", stop_type or self.stop_type)
    if not self.primed:
      self.values = [value] * self.v_size
      self.value_total = self.previous_value_total = value * self.v_size
      self.primed = True
    self.value_total += value - self.values[self.v_pos]
    self.values[self.v_pos] = value
    self.v_pos = (self.v_pos + 1) % self.v_size
    derivative = self.value_total - self.previous_value_total
    self.derivative_total += derivative - self.derivatives[self.d_pos]
    self.derivatives[self.d_pos] = derivative
    self.d_pos = (self.d_pos + 1) % self.d_size
    if self.previous_derivative_total > 0 > self.derivative_total:
      state.data = 1
    elif self.previous_derivative_total < 0 < self.derivative_total:
      state.data = -1
    else:
      state.data = 0
    self.previous_value_total, self.previous_derivative_total = self.value_total, self.derivative_total


def peak_detect_d(*, value: float | None = None, v_size: int = 2, d_size: int = 2, stop_type: StopType = StopType.ERROR) -> PeakDetectD:
  """Create a derivative-based peak detector.

  Args:
    value: Fixed input used instead of state.data.
    v_size: Number of values in the value window.
    d_size: Number of derivatives in the derivative window.
    stop_type: Stop type raised when the input is missing or not numeric.

  Returns:
    PeakDetectD: The processor.
  """
  return PeakDetectD(v_size=v_size, d_size=d_size, stop_type=stop_type, input=value)


@dataclass
class OutlierDetectM:
  """Detect values far above the moving mean.

  Writes 1 when the value exceeds the mean of the window by more than ``factor`` times the absolute mean, otherwise 0. The first sample fills the whole window,
  so the start is not flagged.

  Attributes:
    size: Number of samples in the window.
    factor: Outlier threshold as a multiple of the absolute moving mean.
    stop_type: Stop type raised when the input is missing or not numeric.
    input: Fixed input used instead of state.data when set.
    values: Ring buffer holding the window samples.
    pos: Index in the ring buffer that the next sample replaces.
    primed: Whether the window has been filled with the first sample.
  """

  size: int = 20
  factor: float = 3.5
  stop_type: StopType = StopType.ERROR
  input: float | None = None
  values: list[float] = field(init=False)
  pos: int = 0
  primed: bool = False

  def __post_init__(self) -> None:
    """Allocate the ring buffer.

    Raises:
      ValueError: The window size is less than one.
    """
    if self.size < 1:
      raise ValueError("size must be positive")
    self.values = [0.0] * self.size

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Compare the input with the moving mean, write 1 or 0 to state.data and add the input to the window.

    Args:
      state: Pipeline state whose data is read and replaced.
      stop_type: Overrides the configured stop type.

    Raises:
      PipelineStop: The input is missing or not numeric.
    """
    value = get_number(self, state, "Moving outlier detector", stop_type or self.stop_type)
    self._prime(value)
    mean = sum(self.values) / self.size
    self.values[self.pos], self.pos = value, (self.pos + 1) % self.size
    state.data = int(value - mean > self.factor * abs(mean))

  def _prime(self, value: float) -> None:
    """Fill the window with the first sample, once.

    Args:
      value: First sample.
    """
    if not self.primed:
      self.values = [value] * self.size
      self.primed = True


def outlier_detect_m(*, size: int = 20, factor: float = 3.5, value: float | None = None, stop_type: StopType = StopType.ERROR) -> OutlierDetectM:
  """Create a moving-mean outlier detector.

  Args:
    size: Number of samples in the window.
    factor: Outlier threshold as a multiple of the moving mean.
    value: Fixed input used instead of state.data.
    stop_type: Stop type raised when the input is missing or not numeric.

  Returns:
    OutlierDetectM: The processor.
  """
  return OutlierDetectM(size=size, factor=factor, stop_type=stop_type, input=value)


@dataclass
class OutlierDetectZ(OutlierDetectM):
  """Detect values far from the moving mean in standard deviations.

  Writes 1 above and -1 below the mean by more than ``threshold`` standard deviations, otherwise 0. An outlier enters the window only partly, so one spike
  does not shift the mean much. The inherited ``factor`` is unused.

  Attributes:
    threshold: Outlier threshold in standard deviations.
    influence: Weight, 0 to 1, of an outlier when it enters the window; the remainder is the mean.
    epsilon: Lower limit of the deviation, so a flat signal does not flag every change.
  """

  threshold: float = 3.5
  influence: float = 0.5
  epsilon: float = 0.001

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Compare the input with the moving mean and deviation, write 1, -1 or 0 to state.data and add the input to the window.

    Args:
      state: Pipeline state whose data is read and replaced.
      stop_type: Overrides the configured stop type.

    Raises:
      PipelineStop: The input is missing or not numeric.
    """
    value = get_number(self, state, "Z-score outlier detector", stop_type or self.stop_type)
    self._prime(value)
    mean = sum(self.values) / self.size
    deviation = math.sqrt(sum((item - mean) ** 2 for item in self.values) / self.size)
    deviation = max(deviation, self.epsilon)
    if value - mean > self.threshold * deviation:
      self.values[self.pos] = self.influence * value + (1 - self.influence) * mean
      state.data = 1
    elif value - mean < -self.threshold * deviation:
      self.values[self.pos] = self.influence * value + (1 - self.influence) * mean
      state.data = -1
    else:
      self.values[self.pos], state.data = value, 0
    self.pos = (self.pos + 1) % self.size


def outlier_detect_z(
  *, size: int = 20, threshold: float = 3.5, influence: float = 0.5, epsilon: float = 0.001, value: float | None = None, stop_type: StopType = StopType.ERROR
) -> OutlierDetectZ:
  """Create a z-score outlier detector.

  Args:
    size: Number of samples in the window.
    threshold: Outlier threshold in standard deviations.
    influence: Weight, 0 to 1, of an outlier when it enters the window.
    epsilon: Lower limit of the deviation.
    value: Fixed input used instead of state.data.
    stop_type: Stop type raised when the input is missing or not numeric.

  Returns:
    OutlierDetectZ: The processor.
  """
  return OutlierDetectZ(size=size, factor=0, stop_type=stop_type, input=value, threshold=threshold, influence=influence, epsilon=epsilon)
