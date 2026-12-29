"""Steps interval: minimum-interval gate for pipelines.

The processor passes the first value, then stops values that arrive before the interval has elapsed.

Public API:

  - ``ProcInterval(interval, stop_type=StopType.SILENT, clock=time.monotonic)``: the gate; call it with the pipeline state
  - ``min_interval(interval, *, stop_type=StopType.SILENT, clock=time.monotonic)``: create a gate that passes at most one value per ``interval`` seconds

Behavior:

  - A value that is too early raises ``PipelineStop`` with the configured stop type; the state is not modified.
  - ``clock`` is a monotonic clock in seconds that tests replace.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

# OWN MODULES
from .steps_base import PipelineState, PipelineStop, StopType


# =============================================================================
# STEPS
# =============================================================================
@dataclass
class ProcInterval:
  """Stop values that arrive sooner than a minimum interval after the last passed value.

  Attributes:
    interval: Minimum seconds between two passed values.
    stop_type: StopType raised for a value that is too early.
    clock: Monotonic clock in seconds.
    next_allowed: Clock value from which the next value passes."""

  interval: float
  stop_type: StopType = StopType.SILENT
  clock: Callable[[], float] = time.monotonic
  next_allowed: float = 0.0

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Pass the value and start a new interval, or stop it when the interval has not elapsed.

    Args:
      state (PipelineState): PipelineState of the value; not modified.
      stop_type (StopType | None): StopType to raise when the value is too early.

    Raises:
      PipelineStop: The interval since the last passed value has not elapsed."""
    now = self.clock()
    if now < self.next_allowed:
      raise PipelineStop(f"Value for {state.trigger} within interval of {self.interval} s", stop_type or self.stop_type)
    self.next_allowed = now + self.interval


def min_interval(interval: float, *, stop_type: StopType = StopType.SILENT, clock: Callable[[], float] = time.monotonic) -> ProcInterval:
  """Create a gate that passes at most one value per interval.

  Args:
    interval (float): Minimum seconds between two passed values.
    stop_type (StopType): StopType to raise when a value is too early.
    clock (Callable[[], float]): Monotonic clock in seconds; tests replace it.

  Returns:
    ProcInterval: Gate to call with the pipeline state."""
  return ProcInterval(interval=interval, stop_type=stop_type, clock=clock)
