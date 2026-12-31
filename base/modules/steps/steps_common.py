"""Steps common: helpers shared by the stateful processors in ``steps_stat``, ``steps_detect`` and ``steps_signal``.

Public API:

  - ``Clock``: type of a callable that returns the current Unix timestamp in seconds
  - ``get_input(step, state)``: the fixed ``input`` of a processor when set, otherwise ``state.data``
  - ``get_number(step, state, name, stop_type)``: that input as a float; raises ``PipelineStop`` with ``stop_type`` when it is missing or not a number
  - ``period_start(timestamp, interval, fixed)``: the start timestamp of the period that begins at a timestamp

Behavior:

  - ``period_start`` aligns the start to a multiple of ``interval`` when ``fixed`` is set; otherwise, and when ``interval`` is 0 or less, it returns the timestamp.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Callable
from typing import Any

# OWN MODULES
from .steps_base import PipelineState, PipelineStop, StopType

# =============================================================================
# GLOBALS
# =============================================================================
Clock = Callable[[], int]


# =============================================================================
# HELPERS
# =============================================================================
def period_start(timestamp: int, interval: int, fixed: bool) -> int:
  """Return the start timestamp of the period that begins at a timestamp.

  Args:
    timestamp: Current Unix timestamp in seconds.
    interval: Period length in seconds.
    fixed: Align the start to a multiple of interval; otherwise the period starts at the timestamp.

  Returns:
    int: Period start timestamp; the timestamp itself when interval is 0 or less.
  """
  return timestamp if not fixed or interval <= 0 else (timestamp // interval) * interval


def get_input(step: Any, state: PipelineState) -> Any:
  """Return the fixed input of a processor when set, otherwise state.data.

  Args:
    step: Processor with an ``input`` attribute.
    state: Pipeline state.

  Returns:
    Any: The selected value.
  """
  return state.data if step.input is None else step.input


def get_number(step: Any, state: PipelineState, name: str, stop_type: StopType) -> float:
  """Return the input of a processor as a float.

  Args:
    step: Processor with an ``input`` attribute.
    state: Pipeline state.
    name: Processor name used in the error message.
    stop_type: Stop type raised when the input is unusable.

  Returns:
    float: The numeric input.

  Raises:
    PipelineStop: The input is missing or cannot be converted to a number.
  """
  value = get_input(step, state)
  if value is None:
    raise PipelineStop(f"{name} has no input value", stop_type)
  try:
    return float(value)
  except (TypeError, ValueError):
    raise PipelineStop(f"{name} has invalid input value: {value!r}", stop_type) from None
