"""Steps signal: stateful boolean signal processors: merging, debouncing, thresholds and rate limiting.

Most processors keep their own state and write their result to ``PipelineState.data``.

Public API:

  - ``Merge``, ``Switch``, ``DigitalFilter``, ``AnalogThreshold``, ``TimeLimiter``, ``TimeLimiterHyst``: the processors; call them with the pipeline state.
    ``Switch`` is the debouncer behind the filters and is fed with ``update(trigger, timestamp)``.
  - ``merge_signals(*, init_value=None, do_or=False, invert_out=False)``: combine named boolean signals from a dict in ``state.data`` with AND, or with OR when
    ``do_or`` is set; ``invert_out`` inverts the result
  - ``digital_filter(*, value=None, t_wait2on=120, t_wait2off=120, t_glitch2on=10, t_glitch2off=10, out_invert=False, out_init=False, clock=now_timestamp_int)``:
    debounce a numeric input; a non-zero number, or True, counts as on
  - ``analog_threshold(*, value=None, limit_min=0, limit_max=9999, limit_clamp=True, hyst_min=90, hyst_max=110, t_wait2on=120, t_wait2off=120, t_glitch2on=10,
    t_glitch2off=10, out_invert=False, out_init=False, clock=now_timestamp_int)``: turn an analog input into a debounced on/off output with hysteresis
  - ``time_limiter(*, interval=0, fixed=True, blind=False, value=None, stop_type=StopType.SILENT, clock=now_timestamp_int)``: pass a value only when it changed or
    ``interval`` seconds elapsed; otherwise stop the pipeline
  - ``time_limiter_hyst(*, interval=0, hyst=0, fixed=True, value=None, stop_type=StopType.SILENT, clock=now_timestamp_int)``: pass a value only when it moved more than
    ``hyst`` or ``interval`` seconds elapsed

Behavior:

  - Except ``Merge``, a processor reads its fixed ``input`` (the ``value`` argument) when one is configured and ``state.data`` otherwise.
  - ``clock`` arguments return the current Unix timestamp in seconds and let tests control time.
  - ``Merge`` counts only ``True`` as on; without a dict it writes the previous result again.
  - ``Switch`` ignores the trigger for a wait time after the output changes; then a trigger that asks for a change must hold for the glitch time, so short
    pulses are filtered out.
  - ``digital_filter`` counts a missing or non-numeric input as off, unlike ``analog_threshold``, which keeps the previous value.
  - ``analog_threshold`` goes on at ``hyst_max`` and off at ``hyst_min`` (reversed with ``out_invert``); an input outside the limits is clamped, or ignored when
    ``limit_clamp`` is off. The output stays unchanged until the first input is accepted.
  - ``fixed`` aligns the period starts of the limiters to multiples of ``interval``; ``blind`` passes on elapsed time only. A suppressed value raises
    ``PipelineStop`` with ``stop_type``; ``TimeLimiterHyst`` does not use ``blind``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# OWN MODULES
from core.utils_time import now_timestamp_int

from .steps_base import PipelineState, PipelineStop, StopType
from .steps_common import Clock, get_input, period_start


# =============================================================================
# SIGNAL MERGING
# =============================================================================
@dataclass
class Merge:
  """Combine named boolean signals into one.

  state.data is a dict of signal name to boolean; it updates the stored signals. Only ``True`` counts as on.

  Attributes:
    values: Latest value of each named signal.
    do_or: Combine with OR (any on) instead of AND (all on).
    invert_out: Invert the combined result.
    output: Latest combined result.
  """

  values: dict[str, Any] = field(default_factory=dict)
  do_or: bool = False
  invert_out: bool = False
  output: bool = False

  def __call__(self, state: PipelineState) -> None:
    """Update the stored signals from state.data and write the combined result to state.data. Without a dict the previous result is written again.

    Args:
      state: Pipeline state whose data is read and replaced.
    """
    if state.data is not None:
      self.values.update({str(key): value for key, value in state.data.items()})
      self.output = any(value is True for value in self.values.values()) if self.do_or else all(value is True for value in self.values.values())
      if self.invert_out:
        self.output = not self.output
    state.data = self.output


def merge_signals(*, init_value: dict[str, Any] | None = None, do_or: bool = False, invert_out: bool = False) -> Merge:
  """Create a boolean signal merger.

  Args:
    init_value: Initial named signals; a signal that has no value yet is off.
    do_or: Combine with OR instead of AND.
    invert_out: Invert the combined result.

  Returns:
    Merge: The processor.
  """
  return Merge(dict(init_value or {}), do_or, invert_out)


# =============================================================================
# SIGNAL FILTERS
# =============================================================================
@dataclass
class Switch:
  """Debounce a boolean trigger into a stable output.

  After the output changes it ignores the trigger for a wait time. Then a trigger that asks for a change must hold for the glitch time before the output
  changes, so short pulses are filtered out.

  Attributes:
    wait_on: Seconds after the output went off during which the trigger is ignored.
    wait_off: Seconds after the output went on during which the trigger is ignored.
    glitch_on: Seconds the trigger must hold before the output goes on.
    glitch_off: Seconds the trigger must hold before the output goes off.
    output: Current output.
    wait_time: Timestamp of the last output change.
    glitch_time: Timestamp at which the current trigger started.
    glitch: Whether a trigger is currently being timed.
  """

  wait_on: int
  wait_off: int
  glitch_on: int
  glitch_off: int
  output: bool
  wait_time: int = 0
  glitch_time: int = 0
  glitch: bool = False

  def update(self, trigger: bool, timestamp: int) -> bool:
    """Feed the trigger and return the debounced output.

    Args:
      trigger: True when the input asks for the output to change.
      timestamp: Current Unix timestamp in seconds.

    Returns:
      bool: Current output.
    """
    wait, glitch = (self.wait_off, self.glitch_off) if self.output else (self.wait_on, self.glitch_on)
    if timestamp - self.wait_time < wait:
      return self.output
    if not trigger:
      self.glitch = False
      return self.output
    if not self.glitch:
      self.glitch, self.glitch_time = True, timestamp
    if timestamp - self.glitch_time >= glitch:
      self.output, self.wait_time, self.glitch = not self.output, timestamp, False
    return self.output


@dataclass
class DigitalFilter:
  """Debounce a numeric input; a non-zero number, or True, counts as on.

  A missing or non-numeric input counts as off, unlike AnalogThreshold, which keeps the previous value.

  Attributes:
    switch: Debouncer that holds the output.
    invert: Treat the input as inverted.
    clock: Returns the current Unix timestamp.
    input: Fixed input used instead of state.data when set.
  """

  switch: Switch
  invert: bool
  clock: Clock
  input: float | None = None

  def __call__(self, state: PipelineState) -> None:
    """Debounce the input and write the boolean output to state.data.

    Args:
      state: Pipeline state whose data is read and replaced.
    """
    data = get_input(self, state)
    value = data is True or (isinstance(data, (int, float)) and data != 0)
    active = value != self.invert
    trigger = not active if self.switch.output else active
    state.data = self.switch.update(trigger, self.clock())


def digital_filter(
  *,
  value: float | None = None,
  t_wait2on: int = 120,
  t_wait2off: int = 120,
  t_glitch2on: int = 10,
  t_glitch2off: int = 10,
  out_invert: bool = False,
  out_init: bool = False,
  clock: Clock = now_timestamp_int,
) -> DigitalFilter:
  """Create a debounced on/off filter for a numeric input.

  Args:
    value: Fixed input used instead of state.data.
    t_wait2on: Seconds after the output went off during which the input is ignored.
    t_wait2off: Seconds after the output went on during which the input is ignored.
    t_glitch2on: Seconds the input must stay on before the output goes on.
    t_glitch2off: Seconds the input must stay off before the output goes off.
    out_invert: Treat the input as inverted.
    out_init: Initial output.
    clock: Returns the current Unix timestamp.

  Returns:
    DigitalFilter: The processor.
  """
  return DigitalFilter(Switch(t_wait2on, t_wait2off, t_glitch2on, t_glitch2off, out_init), out_invert, clock, value)


@dataclass
class AnalogThreshold:
  """Turn an analog input into a debounced on/off output with hysteresis.

  The output goes on when the value reaches ``hyst_max`` and off when it falls to ``hyst_min``; with ``invert`` it goes on at ``hyst_min`` and off at
  ``hyst_max``. A missing input keeps the previous value, and the output stays unchanged until the first input is accepted.

  Attributes:
    switch: Debouncer that holds the output.
    minimum: Lowest accepted input.
    maximum: Highest accepted input.
    clamp: Limit an input outside the range to the nearest limit; otherwise the input is ignored and the previous value stays.
    hyst_min: Value at or below which the value counts as low.
    hyst_max: Value at or above which the value counts as high.
    invert: Output on for a low value instead of a high value.
    clock: Returns the current Unix timestamp.
    input: Fixed input used instead of state.data when set.
    value: Latest accepted input; None until the first one is accepted.
  """

  switch: Switch
  minimum: float
  maximum: float
  clamp: bool
  hyst_min: float
  hyst_max: float
  invert: bool
  clock: Clock
  input: float | None = None
  value: float | None = None

  def __call__(self, state: PipelineState) -> None:
    """Update the value and write the debounced boolean output to state.data.

    Args:
      state: Pipeline state whose data is read and replaced.
    """
    raw = get_input(self, state)
    if raw is not None:
      number = float(raw)
      if self.minimum <= number <= self.maximum:
        self.value = number
      elif self.clamp:
        self.value = self.minimum if number < self.minimum else self.maximum
    if self.value is None:
      state.data = self.switch.output
      return
    low, high = self.value <= self.hyst_min, self.value >= self.hyst_max
    wants_on, wants_off = (low, high) if self.invert else (high, low)
    trigger = wants_off if self.switch.output else wants_on
    state.data = self.switch.update(trigger, self.clock())


def analog_threshold(
  *,
  value: float | None = None,
  limit_min: float = 0,
  limit_max: float = 9999,
  limit_clamp: bool = True,
  hyst_min: float = 90,
  hyst_max: float = 110,
  t_wait2on: int = 120,
  t_wait2off: int = 120,
  t_glitch2on: int = 10,
  t_glitch2off: int = 10,
  out_invert: bool = False,
  out_init: bool = False,
  clock: Clock = now_timestamp_int,
) -> AnalogThreshold:
  """Create an analog threshold with hysteresis and debounce.

  Args:
    value: Fixed input used instead of state.data.
    limit_min: Lowest accepted input.
    limit_max: Highest accepted input.
    limit_clamp: Limit an input outside the range to the nearest limit; otherwise it is ignored.
    hyst_min: Value at or below which the value counts as low.
    hyst_max: Value at or above which the value counts as high.
    t_wait2on: Seconds after the output went off during which the input is ignored.
    t_wait2off: Seconds after the output went on during which the input is ignored.
    t_glitch2on: Seconds the input must stay beyond the threshold before the output goes on.
    t_glitch2off: Seconds the input must stay beyond the threshold before the output goes off.
    out_invert: Output on for a low value instead of a high value.
    out_init: Initial output.
    clock: Returns the current Unix timestamp.

  Returns:
    AnalogThreshold: The processor.
  """
  return AnalogThreshold(Switch(t_wait2on, t_wait2off, t_glitch2on, t_glitch2off, out_init), limit_min, limit_max, limit_clamp, hyst_min, hyst_max, out_invert, clock, value)


@dataclass
class TimeLimiter:
  """Pass a value only when it changed or the interval has elapsed; otherwise stop the pipeline.

  Attributes:
    interval: Seconds after which the value passes again even when it did not change.
    fixed: Align period starts to multiples of interval instead of the moment the value passed.
    blind: Pass on elapsed time only; a changed value does not pass early.
    stop_type: Stop type raised when the value is suppressed.
    clock: Returns the current Unix timestamp.
    input: Fixed input used instead of state.data when set.
    previous_time: Start timestamp of the current period.
    result: Latest value.
  """

  interval: int
  fixed: bool
  blind: bool
  stop_type: StopType
  clock: Clock
  input: float | None = None
  previous_time: int = 0
  result: float = 0.0

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Write the value to state.data when it may pass.

    Args:
      state: Pipeline state whose data is read and replaced.
      stop_type: Overrides the configured stop type.

    Raises:
      PipelineStop: The value is suppressed.
    """
    timestamp = self.clock()
    previous = self.result
    value = get_input(self, state)
    if value is not None:
      self.result = float(value)
    if (not self.blind and self.result != previous) or timestamp - self.previous_time >= self.interval:
      self.previous_time = period_start(timestamp, self.interval, self.fixed)
      state.data = self.result
      return
    raise PipelineStop("Time limiter suppressed value", stop_type or self.stop_type)


def time_limiter(
  *, interval: int = 0, fixed: bool = True, blind: bool = False, value: float | None = None, stop_type: StopType = StopType.SILENT, clock: Clock = now_timestamp_int
) -> TimeLimiter:
  """Create a processor that limits how often a value passes.

  Args:
    interval: Seconds after which the value passes again even when it did not change.
    fixed: Align period starts to multiples of interval.
    blind: Pass on elapsed time only.
    value: Fixed input used instead of state.data.
    stop_type: Stop type raised when the value is suppressed.
    clock: Returns the current Unix timestamp.

  Returns:
    TimeLimiter: The processor.
  """
  return TimeLimiter(interval, fixed, blind, stop_type, clock, value)


@dataclass
class TimeLimiterHyst(TimeLimiter):
  """Pass a value only when it moved more than the hysteresis or the interval has elapsed; otherwise stop the pipeline.

  The inherited ``blind`` is unused.

  Attributes:
    hysteresis: Smallest change from the last passed value that passes early.
    previous_value: Last value that passed.
  """

  hysteresis: float = 0.0
  previous_value: float = 0.0

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Write the value to state.data when it may pass.

    Args:
      state: Pipeline state whose data is read and replaced.
      stop_type: Overrides the configured stop type.

    Raises:
      PipelineStop: The value is suppressed.
    """
    timestamp = self.clock()
    value = get_input(self, state)
    if value is not None:
      self.result = float(value)
    if abs(self.result - self.previous_value) > self.hysteresis or timestamp - self.previous_time >= self.interval:
      self.previous_time = period_start(timestamp, self.interval, self.fixed)
      self.previous_value = self.result
      state.data = self.result
      return
    raise PipelineStop("Hysteresis time limiter suppressed value", stop_type or self.stop_type)


def time_limiter_hyst(
  *, interval: int = 0, hyst: float = 0, fixed: bool = True, value: float | None = None, stop_type: StopType = StopType.SILENT, clock: Clock = now_timestamp_int
) -> TimeLimiterHyst:
  """Create a processor that limits how often a value passes, with hysteresis.

  Args:
    interval: Seconds after which the value passes again even when it did not change much.
    hyst: Smallest change from the last passed value that passes early.
    fixed: Align period starts to multiples of interval.
    value: Fixed input used instead of state.data.
    stop_type: Stop type raised when the value is suppressed.
    clock: Returns the current Unix timestamp.

  Returns:
    TimeLimiterHyst: The processor.
  """
  return TimeLimiterHyst(interval, fixed, False, stop_type, clock, value, hysteresis=hyst)
