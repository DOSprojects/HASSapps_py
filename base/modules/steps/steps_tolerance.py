"""Steps tolerance: spike suppression based on a numeric tolerance.

The processor confirms values within tolerance and stops on unconfirmed changes or invalid input.

Public API:

  - ``ProcTolerance``: the gate; call it with the pipeline state. It holds its own state, so use one per signal.
  - ``in_tolerance(tolerance, *, agree=2, value=None, stop_type=StopType.SILENT)``: create a gate that passes a value only when it lies within ``tolerance`` of
    the previous value; ``agree`` is the number of consecutive agreeing values that make a change real

Behavior:

  - The first value is stored and stops the run. A value within tolerance becomes the new reference and passes. A value outside tolerance stops the run, so a
    single spike is dropped.
  - When ``agree`` values in a row lie outside the tolerance of the reference and within the tolerance of each other, the change is real: the last one becomes
    the new reference and passes.
  - Until one value has passed, a rejected value becomes the new reference, so the gate cannot lock onto a wrong first value.
  - A tolerance of 0 turns the gate off. ``agree`` below 1 raises ``ValueError``.
  - A value that is not a number stops the run with the configured stop type.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from dataclasses import dataclass

# OWN MODULES
from .steps_base import PipelineState, PipelineStop, StopType


# =============================================================================
# TOLERANCE PROCESSOR
# =============================================================================
@dataclass
class ProcTolerance:
  """Suppress spikes: pass a value only when it lies within a tolerance of the previous value.

  The first value is stored and stops the run. A value within tolerance becomes the new reference and passes. A value outside tolerance stops the run, so a single
  spike is dropped. When ``agree`` values in a row lie outside the tolerance of the reference and within the tolerance of each other, the change is real: the
  last one becomes the new reference and passes. Until one value has passed, a rejected value becomes the new reference, so the gate cannot lock onto a wrong
  first value. A tolerance of 0 turns the gate off. Use one gate per signal.

  Attributes:
    tolerance: Largest accepted distance from the reference value; 0 turns the gate off.
    input: Fixed input used instead of state.data when set.
    stop_type: Stop type raised for a rejected or invalid value.
    agree: Number of consecutive values, outside the tolerance of the reference and within the tolerance of each other, that make a change real; at least 1,
      where 1 accepts every change.
    value: Reference value; None until the first value arrives.
    confirmed: Whether a value has passed the gate.
    candidate: Latest rejected value that may start a real change; None when there is none.
    streak: Number of consecutive agreeing rejected values, including the candidate.
  """

  tolerance: float
  input: float | None = None
  stop_type: StopType = StopType.SILENT
  agree: int = 2
  value: float | None = None
  confirmed: bool = False
  candidate: float | None = None
  streak: int = 0

  def __post_init__(self) -> None:
    """Check the configuration.

    Raises:
      ValueError: ``agree`` is less than one.
    """
    if self.agree < 1:
      raise ValueError("agree must be at least 1")

  def __call__(self, state: PipelineState, *, stop_type: StopType | None = None) -> None:
    """Pass the value on when it is within tolerance or a confirmed change, otherwise stop the run.

    Args:
      state: State whose data is read and, for a number, replaced by its float value.
      stop_type: Overrides the configured stop type.

    Raises:
      PipelineStop: The input is not a number, is the first value, or is a rejected value.
    """
    if self.tolerance == 0:
      return
    raw = self.input if self.input is not None else state.data
    try:
      value = float(raw)
    except (TypeError, ValueError):
      raise PipelineStop(f"Tolerance requires a number: {raw!r}", stop_type or self.stop_type) from None
    state.data = value
    if self.value is None:
      self.value = value
      self.confirmed = False
      raise PipelineStop(f"First value for {state.trigger} stored but not confirmed: {value}", stop_type or self.stop_type)
    previous = self.value
    if abs(value - previous) <= self.tolerance:
      self.value = value
      self.confirmed = True
      self.candidate, self.streak = None, 0
      return
    if not self.confirmed:
      self.value = value
      raise PipelineStop(
        f"Value {value} for {state.trigger} outside tolerance ({self.tolerance}) from last value {previous}",
        stop_type or self.stop_type,
      )
    if self.candidate is not None and abs(value - self.candidate) <= self.tolerance:
      self.streak += 1
    else:
      self.streak = 1
    self.candidate = value
    if self.streak >= self.agree:
      self.value = value
      self.candidate, self.streak = None, 0
      return
    raise PipelineStop(
      f"Value {value} for {state.trigger} outside tolerance ({self.tolerance}) from last value {previous}, agreeing {self.streak} of {self.agree}",
      stop_type or self.stop_type,
    )


def in_tolerance(tolerance: float, *, agree: int = 2, value: float | None = None, stop_type: StopType = StopType.SILENT) -> ProcTolerance:
  """Create a gate that suppresses spikes outside a tolerance of the previous value.

  Args:
    tolerance: Largest accepted distance from the previous value; 0 turns the gate off.
    agree: Number of consecutive values that agree with each other, outside the tolerance of the reference, that make a change real; at least 1.
    value: Fixed input used instead of state.data.
    stop_type: Stop type raised for a rejected value.

  Returns:
    ProcTolerance: Gate to call with the pipeline state; it holds its own state, so use one per signal.

  Raises:
    ValueError: ``agree`` is less than one.
  """
  return ProcTolerance(tolerance=tolerance, input=value, stop_type=stop_type, agree=agree)
