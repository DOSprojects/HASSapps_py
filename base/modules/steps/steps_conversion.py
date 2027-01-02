"""Steps conversion: common value conversion processors.

Conversions replace ``PipelineState.data`` and raise the configured stop type when input cannot be represented. Every step reads ``value`` when it is given and
``state.data`` otherwise.

Public API:

  - ``to_bool(state, value=None, *, stop_type=StopType.ERROR)``: convert to a boolean
  - ``to_int(state, value=None, *, stop_type=StopType.ERROR)``: convert to an integer
  - ``to_float(state, *, digits, value=None, stop_type=StopType.ERROR)``: convert to a float rounded to ``digits`` decimals
  - ``float_scale(state, *, scale, digits, value=None, stop_type=StopType.ERROR)``: multiply by ``scale`` and round
  - ``float_o_scale(state, *, offset1, scale, offset2, digits, value=None, stop_type=StopType.ERROR)``: compute ``(input + offset1) * scale + offset2`` and round
  - ``timestr_to_timestamp(state, *, pattern, offset=0, value=None, stop_type=StopType.ERROR)``: parse a time string with a ``strptime`` ``pattern`` into a Unix timestamp
  - ``timestamp_to_timestr(state, *, offset=0, value=None, stop_type=StopType.ERROR)``: format a Unix timestamp as an ISO 8601 string with milliseconds

Behavior:

  - ``to_bool`` keeps a bool, reads a finite number as True when it is not zero, and accepts the text 1, true, on, 0, false or off (any case, surrounding spaces ignored).
  - ``to_int`` truncates a number toward zero; text must be a whole number, so ``"3.0"`` fails.
  - ``offset`` of the time steps is a fixed UTC offset in seconds east, not a time zone, so daylight saving is not applied.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import datetime
import math
from typing import Any

from core.utils import parse_bool

# OWN MODULES
from .steps_base import PipelineState, PipelineStop, StopType


# =============================================================================
# STEPS
# =============================================================================
def to_bool(state: PipelineState, value: Any = None, *, stop_type: StopType = StopType.ERROR) -> None:
  """Convert the input to a boolean.

  A bool is kept, a finite number is True when it is not zero, and the text 1, true, on, 0, false or off (any case, surrounding spaces ignored) is accepted.

  Args:
    state: State whose data is read and replaced.
    value: Input used instead of state.data.
    stop_type: Stop type used when the input cannot be converted.

  Raises:
    PipelineStop: The input is not a bool, a finite number or one of the accepted texts.
  """
  source = state.data if value is None else value
  if isinstance(source, bool):
    state.data = source
  elif isinstance(source, (int, float)) and math.isfinite(source):
    state.data = source != 0
  elif isinstance(source, str) and parse_bool(source) is not None:
    state.data = parse_bool(source)
  else:
    raise PipelineStop(f"to_bool conversion failed, value={source!r}", stop_type)


def to_int(state: PipelineState, value: Any = None, *, stop_type: StopType = StopType.ERROR) -> None:
  """Convert the input to an integer; a number is truncated toward zero.

  Text must be a whole number, so ``"3.0"`` fails.

  Args:
    state: State whose data is read and replaced.
    value: Input used instead of state.data.
    stop_type: Stop type used when the input cannot be converted.

  Raises:
    PipelineStop: The input is not a valid integer.
  """
  source = state.data if value is None else value
  try:
    state.data = int(source.strip()) if isinstance(source, str) else int(source)
  except (TypeError, ValueError, OverflowError):
    raise PipelineStop(f"to_int conversion failed, value={source!r}", stop_type) from None


def to_float(state: PipelineState, *, digits: int, value: Any = None, stop_type: StopType = StopType.ERROR) -> None:
  """Convert the input to a float rounded to a number of decimals.

  Args:
    state: State whose data is read and replaced.
    digits: Decimal places of the result.
    value: Input used instead of state.data.
    stop_type: Stop type used when the input is not numeric.

  Raises:
    PipelineStop: The input is not numeric.
  """
  _set_float(state, state.data if value is None else value, 1, 0, digits, "to_float", stop_type)


def float_scale(state: PipelineState, *, scale: float, digits: int, value: Any = None, stop_type: StopType = StopType.ERROR) -> None:
  """Multiply the input by a scale and round the result.

  Args:
    state: State whose data is read and replaced.
    scale: Multiplier.
    digits: Decimal places of the result.
    value: Input used instead of state.data.
    stop_type: Stop type used when the input is not numeric.

  Raises:
    PipelineStop: The input is not numeric.
  """
  _set_float(state, state.data if value is None else value, scale, 0, digits, "float_scale", stop_type)


def float_o_scale(state: PipelineState, *, offset1: float, scale: float, offset2: float, digits: int, value: Any = None, stop_type: StopType = StopType.ERROR) -> None:
  """Compute ``(input + offset1) * scale + offset2`` and round the result.

  Args:
    state: State whose data is read and replaced.
    offset1: Offset added before scaling.
    scale: Multiplier.
    offset2: Offset added after scaling.
    digits: Decimal places of the result.
    value: Input used instead of state.data.
    stop_type: Stop type used when the input is not numeric.

  Raises:
    PipelineStop: The input is not numeric.
  """
  _set_float(state, state.data if value is None else value, scale, offset1, digits, "float_o_scale", stop_type, offset2)


def timestr_to_timestamp(state: PipelineState, *, pattern: str, offset: float = 0, value: Any = None, stop_type: StopType = StopType.ERROR) -> None:
  """Parse a time string into a Unix timestamp.

  The string is read as a time at a fixed UTC offset, not as a time zone, so daylight saving is not applied.

  Args:
    state: State whose data is read and replaced.
    pattern: ``strptime`` pattern of the text, for example ``%Y-%m-%d %H:%M:%S``.
    offset: Offset of the string time from UTC, in seconds east.
    value: Input used instead of state.data.
    stop_type: Stop type used when the input cannot be parsed.

  Raises:
    PipelineStop: The input does not match the pattern or cannot form a timestamp.
  """
  source = state.data if value is None else value
  try:
    parsed = datetime.datetime.strptime(str(source), pattern)
    state.data = parsed.replace(tzinfo=datetime.timezone(datetime.timedelta(seconds=offset))).timestamp()
  except (TypeError, ValueError, OverflowError):
    raise PipelineStop(f"timestr_to_timestamp conversion failed, value={source!r}, pattern={pattern!r}", stop_type) from None


def timestamp_to_timestr(state: PipelineState, *, offset: float = 0, value: Any = None, stop_type: StopType = StopType.ERROR) -> None:
  """Format a Unix timestamp as an ISO 8601 string with milliseconds.

  Args:
    state: State whose data is read and replaced.
    offset: UTC offset of the result, in seconds east; a fixed offset, not a time zone.
    value: Input used instead of state.data.
    stop_type: Stop type used when the timestamp is invalid.

  Raises:
    PipelineStop: The timestamp is not a finite number or is out of range.
  """
  source = state.data if value is None else value
  try:
    timestamp = float(source)
    # 2.5e11 seconds is about the year 9900, beyond what datetime can format.
    if not math.isfinite(timestamp) or abs(timestamp + offset) >= 2.5e11:
      raise ValueError
    timezone = datetime.timezone(datetime.timedelta(seconds=offset))
    parsed = datetime.datetime.fromtimestamp(timestamp, timezone)
    state.data = parsed.isoformat(timespec="milliseconds")
  except (TypeError, ValueError, OverflowError, OSError):
    raise PipelineStop(f"timestamp_to_timestr conversion failed, value={source!r}", stop_type) from None


# =============================================================================
# HELPERS
# =============================================================================
def _set_float(state: PipelineState, source: Any, scale: float, offset: float, digits: int, name: str, stop_type: StopType, offset2: float = 0) -> None:
  """Write ``round((source + offset) * scale + offset2, digits)`` to state.data.

  Args:
    state: State whose data is replaced.
    source: Value to convert.
    scale: Multiplier.
    offset: Offset added before scaling.
    digits: Decimal places of the result.
    name: Name of the calling step, used in the error message.
    stop_type: Stop type used when the source is not numeric.
    offset2: Offset added after scaling.

  Raises:
    PipelineStop: The source is not numeric.
  """
  try:
    state.data = round((float(source) + offset) * scale + offset2, digits)
  except (TypeError, ValueError, OverflowError):
    raise PipelineStop(f"{name} conversion failed, value={source!r}", stop_type) from None
