"""Steps stat: stateful accumulators, rolling windows and period aggregates.

Each processor keeps its own history and writes a derived value to ``PipelineState.data``. Factories create the processors.

Public API:

  - ``Totalise``, ``RollingAverage``, ``AggregateRun``, ``AggregateSimple``, ``Difference``, ``Derivate``, ``Predict``: the processors; call them with the
    pipeline state
  - ``totalise(*, value=None, maxvalue=9007199254740990.0)``: running total of the input that wraps by subtracting ``maxvalue`` while it is exceeded
  - ``rolling_average(*, size, digits, value=None)``: the average of the most recent ``size`` inputs, rounded to ``digits``
  - ``aggregate_run(*, size=1, value=None, stop_type=StopType.ERROR)``: the tuple (total, minimum, maximum) of the most recent ``size`` samples
  - ``aggregate_simple(*, value=None, flow=False, interval=0, fixed=True, clock=now_timestamp_int)``: the tuple (total, minimum, maximum) of the inputs within a time period
  - ``difference(*, size=2, value=None, stop_type=StopType.ERROR)``: the change of the rolling average between successive inputs
  - ``derivate(*, size=2, value=None, stop_type=StopType.ERROR, clock=now_timestamp_int)``: the change of the rolling average per second
  - ``predict(*, value=None, flow=False, interval=0, fixed=True, clock=now_timestamp_int)``: estimate the total at the end of a period from the latest value or rate

Behavior:

  - A processor reads its fixed ``input`` (the ``value`` argument) when one is configured and ``state.data`` otherwise.
  - ``clock`` arguments return the current Unix timestamp in seconds and let tests control time.
  - ``rolling_average`` counts the missing samples as 0.0 until the window is full; ``totalise`` leaves the total unchanged for a missing input.
  - ``aggregate_simple`` and ``predict`` start a new period every ``interval`` seconds, aligned to multiples of ``interval`` when ``fixed`` is set; with an
    interval of 0 every call starts a new period. With ``flow`` the inputs are rates, divided by the seconds since the previous input.
  - A missing or non-numeric input of the windowed processors raises ``PipelineStop`` with ``stop_type``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math
from dataclasses import dataclass, field

# OWN MODULES
from core.utils_time import now_timestamp_int

from .steps_base import PipelineState, StopType
from .steps_common import Clock, get_input, get_number, period_start


# =============================================================================
# ACCUMULATORS AND WINDOWS
# =============================================================================
@dataclass
class Totalise:
  """Accumulate input into a running total that wraps above a maximum.

  Attributes:
    maxvalue: The total wraps by subtracting this value while it is exceeded.
    input: Fixed input used instead of state.data when set.
    total: Current running total.
  """

  maxvalue: float = 9007199254740990.0
  input: float | None = None
  total: float = 0.0

  def __call__(self, state: PipelineState) -> None:
    """Add the input to the total and write the total to state.data. A missing input leaves the total unchanged.

    Args:
      state: Pipeline state whose data is read and replaced.
    """
    value = get_input(self, state)
    if value is not None:
      self.total += float(value)
      while self.total > self.maxvalue:
        self.total -= self.maxvalue
    state.data = self.total


def totalise(*, value: float | None = None, maxvalue: float = 9007199254740990.0) -> Totalise:
  """Create a running-total processor.

  Args:
    value: Fixed input used instead of state.data.
    maxvalue: Value above which the total wraps around.

  Returns:
    Totalise: The processor.
  """
  return Totalise(maxvalue=maxvalue, input=value)


@dataclass
class RollingAverage:
  """Average the most recent inputs.

  Until the window is full the missing samples count as 0.0.

  Attributes:
    size: Number of samples in the window.
    digits: Decimal places of the written average.
    input: Fixed input used instead of state.data when set.
    values: Ring buffer holding the window samples.
    pos: Index in the ring buffer that the next sample replaces.
    total: Sum of the samples in the ring buffer.
  """

  size: int
  digits: int
  input: float | None = None
  values: list[float] = field(init=False)
  pos: int = 0
  total: float = 0.0

  def __post_init__(self) -> None:
    """Allocate the ring buffer.

    Raises:
      ValueError: The window size is less than one.
    """
    if self.size < 1:
      raise ValueError("size must be positive")
    self.values = [0.0] * self.size

  def __call__(self, state: PipelineState) -> None:
    """Add the input to the window and write the rounded average to state.data.

    Args:
      state: Pipeline state whose data is read and replaced.
    """
    value = float(get_input(self, state))
    self.total += value - self.values[self.pos]
    self.values[self.pos] = value
    self.pos = (self.pos + 1) % self.size
    state.data = round(self.total / self.size, self.digits)


def rolling_average(*, size: int, digits: int, value: float | None = None) -> RollingAverage:
  """Create a rolling-average processor.

  Args:
    size: Number of samples in the window.
    digits: Decimal places of the written average.
    value: Fixed input used instead of state.data.

  Returns:
    RollingAverage: The processor.
  """
  return RollingAverage(size=size, digits=digits, input=value)


@dataclass
class AggregateRun:
  """Report the total, minimum, and maximum of the most recent samples.

  Attributes:
    size: Number of samples in the window.
    stop_type: Stop type raised when the input is missing or not numeric.
    input: Fixed input used instead of state.data when set.
    values: Ring buffer holding the window samples.
    pos: Index in the ring buffer that the next sample replaces.
    count: Number of samples held, up to size.
    total: Sum of the samples held.
  """

  size: int = 1
  stop_type: StopType = StopType.ERROR
  input: float | None = None
  values: list[float] = field(init=False)
  pos: int = 0
  count: int = 0
  total: float = 0.0

  def __post_init__(self) -> None:
    """Allocate the ring buffer.

    Raises:
      ValueError: The window size is less than one.
    """
    if self.size < 1:
      raise ValueError("size must be positive")
    self.values = [0.0] * self.size

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Add the input to the window and write the tuple (total, minimum, maximum) to state.data.

    Args:
      state: Pipeline state whose data is read and replaced.
      stop_type: Overrides the configured stop type.

    Raises:
      PipelineStop: The input is missing or not numeric.
    """
    value = get_number(self, state, "Aggregate", stop_type or self.stop_type)
    if self.count < self.size:
      self.count += 1
      self.total += value
    else:
      self.total += value - self.values[self.pos]
    self.values[self.pos] = value
    self.pos = (self.pos + 1) % self.size
    window = self.values[: self.count]
    state.data = (self.total, min(window), max(window))


def aggregate_run(*, size: int = 1, value: float | None = None, stop_type: StopType = StopType.ERROR) -> AggregateRun:
  """Create a rolling total, minimum, and maximum processor.

  Args:
    size: Number of samples in the window.
    value: Fixed input used instead of state.data.
    stop_type: Stop type raised when the input is missing or not numeric.

  Returns:
    AggregateRun: The processor.
  """
  return AggregateRun(size=size, stop_type=stop_type, input=value)


@dataclass
class AggregateSimple:
  """Report the total, minimum, and maximum of the inputs within a time period.

  A new period starts when ``interval`` seconds have passed since the previous period start; it then clears the totals.

  Attributes:
    interval: Period length in seconds; 0 starts a new period on every call.
    flow: Treat inputs as rates and divide each by the seconds since the previous input before adding.
    fixed: Align period starts to multiples of interval instead of the moment of the first call.
    clock: Returns the current Unix timestamp.
    input: Fixed input used instead of state.data when set.
    period: Start timestamp of the current period.
    previous_time: Timestamp of the previous input, used when flow is set.
    total: Sum of the inputs in the period.
    minimum: Smallest input in the period, NaN when there is none.
    maximum: Largest input in the period, NaN when there is none.
    count: Number of inputs in the period.
  """

  interval: int = 0
  flow: bool = False
  fixed: bool = True
  clock: Clock = now_timestamp_int
  input: float | None = None
  period: int = 0
  previous_time: int = 0
  total: float = 0.0
  minimum: float = math.nan
  maximum: float = math.nan
  count: int = 0

  def __call__(self, state: PipelineState) -> None:
    """Add the input to the period and write the tuple (total, minimum, maximum) to state.data.

    Args:
      state: Pipeline state whose data is read and replaced.
    """
    timestamp = self.clock()
    if timestamp - self.period >= self.interval:
      self.period = period_start(timestamp, self.interval, self.fixed)
      self.total, self.minimum, self.maximum, self.count = 0.0, math.nan, math.nan, 0
    value = get_input(self, state)
    if value is not None:
      number = float(value)
      if self.flow:
        delta = timestamp - self.previous_time
        self.total += number / delta if delta > 0 else number
        self.previous_time = timestamp
      else:
        self.total += number
      self.minimum = number if self.count == 0 else min(self.minimum, number)
      self.maximum = number if self.count == 0 else max(self.maximum, number)
      self.count += 1
    state.data = (self.total, self.minimum, self.maximum)


def aggregate_simple(*, value: float | None = None, flow: bool = False, interval: int = 0, fixed: bool = True, clock: Clock = now_timestamp_int) -> AggregateSimple:
  """Create a period total, minimum, and maximum processor.

  Args:
    value: Fixed input used instead of state.data.
    flow: Treat inputs as rates that are divided by the elapsed seconds.
    interval: Period length in seconds.
    fixed: Align period starts to multiples of interval.
    clock: Returns the current Unix timestamp.

  Returns:
    AggregateSimple: The processor.
  """
  return AggregateSimple(interval, flow, fixed, clock, value)


@dataclass
class Difference:
  """Report the change of the rolling average between successive inputs.

  Attributes:
    size: Number of samples in the averaging window.
    stop_type: Stop type raised when the input is missing or not numeric.
    input: Fixed input used instead of state.data when set.
    values: Ring buffer holding the window samples.
    pos: Index in the ring buffer that the next sample replaces.
    total: Sum of the samples in the ring buffer.
    previous: Rolling average at the previous input.
  """

  size: int = 2
  stop_type: StopType = StopType.ERROR
  input: float | None = None
  values: list[float] = field(init=False)
  pos: int = 0
  total: float = 0.0
  previous: float = 0.0

  def __post_init__(self) -> None:
    """Allocate the ring buffer.

    Raises:
      ValueError: The window size is less than one.
    """
    if self.size < 1:
      raise ValueError("size must be positive")
    self.values = [0.0] * self.size

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Add the input to the window and write the change of the average to state.data.

    Args:
      state: Pipeline state whose data is read and replaced.
      stop_type: Overrides the configured stop type.

    Raises:
      PipelineStop: The input is missing or not numeric.
    """
    value = get_number(self, state, "Difference", stop_type or self.stop_type)
    self.total += value - self.values[self.pos]
    self.values[self.pos] = value
    self.pos = (self.pos + 1) % self.size
    average = self.total / self.size
    state.data = average - self.previous
    self.previous = average


def difference(*, size: int = 2, value: float | None = None, stop_type: StopType = StopType.ERROR) -> Difference:
  """Create a rolling-average difference processor.

  Args:
    size: Number of samples in the averaging window.
    value: Fixed input used instead of state.data.
    stop_type: Stop type raised when the input is missing or not numeric.

  Returns:
    Difference: The processor.
  """
  return Difference(size=size, stop_type=stop_type, input=value)


@dataclass
class Derivate(Difference):
  """Report the change of the rolling average per second.

  Attributes:
    clock: Returns the current Unix timestamp.
    previous_time: Timestamp of the previous input.
  """

  clock: Clock = now_timestamp_int
  previous_time: int = 0

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Write the change of the rolling average divided by the seconds since the previous input to state.data.

    The change is not divided when no time has passed.

    Args:
      state: Pipeline state whose data is read and replaced.
      stop_type: Overrides the configured stop type.

    Raises:
      PipelineStop: The input is missing or not numeric.
    """
    current = self.clock()
    super().__call__(state, stop_type=stop_type)
    delta = current - self.previous_time
    if delta > 0:
      state.data /= delta
    self.previous_time = current


def derivate(*, size: int = 2, value: float | None = None, stop_type: StopType = StopType.ERROR, clock: Clock = now_timestamp_int) -> Derivate:
  """Create a rolling-average derivative processor.

  Args:
    size: Number of samples in the averaging window.
    value: Fixed input used instead of state.data.
    stop_type: Stop type raised when the input is missing or not numeric.
    clock: Returns the current Unix timestamp.

  Returns:
    Derivate: The processor.
  """
  return Derivate(size=size, stop_type=stop_type, input=value, clock=clock)


@dataclass
class Predict:
  """Estimate the total at the end of a period from the latest value or rate.

  Attributes:
    interval: Period length in seconds.
    flow: Treat inputs as rates; the latest rate is the input divided by the seconds since the previous call.
    fixed: Align period starts to multiples of interval instead of the moment of the first call.
    clock: Returns the current Unix timestamp.
    input: Fixed input used instead of state.data when set.
    previous_time: Timestamp of the previous call.
    period: Start timestamp of the current period.
    value: Latest value or rate.
    total: Sum of the inputs in the current period; cleared when a new period starts.
    result: Latest estimate; kept unchanged on the call that starts a new period.
  """

  interval: int = 0
  flow: bool = False
  fixed: bool = True
  clock: Clock = now_timestamp_int
  input: float | None = None
  previous_time: int = 0
  period: int = 0
  value: float = 0.0
  total: float = 0.0
  result: float = 0.0

  def __call__(self, state: PipelineState) -> None:
    """Update the estimate and write it to state.data.

    Args:
      state: Pipeline state whose data is read and replaced.
    """
    timestamp = self.clock()
    delta = timestamp - self.previous_time
    value = get_input(self, state)
    new_period = timestamp - self.period >= self.interval
    if new_period:
      self.period = period_start(timestamp, self.interval, self.fixed)
      self.total = 0.0
    if value is not None:
      number = float(value)
      self.value = number / delta if self.flow and delta > 0 else number
      self.total += number
    if not new_period and timestamp - self.period > 0:
      self.result = self.total + self.value * self.interval
    self.previous_time = timestamp
    state.data = self.result


def predict(*, value: float | None = None, flow: bool = False, interval: int = 0, fixed: bool = True, clock: Clock = now_timestamp_int) -> Predict:
  """Create a period-end estimate processor.

  Args:
    value: Fixed input used instead of state.data.
    flow: Treat inputs as rates that are divided by the elapsed seconds.
    interval: Period length in seconds.
    fixed: Align period starts to multiples of interval.
    clock: Returns the current Unix timestamp.

  Returns:
    Predict: The processor.
  """
  return Predict(interval, flow, fixed, clock, value)
