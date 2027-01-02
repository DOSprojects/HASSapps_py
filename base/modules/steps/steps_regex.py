"""Steps regex: regular-expression processors.

Processors extract capture groups from text, convert them, and store the result in ``PipelineState.data``.

Public API:

  - ``int_re(state, *, pattern, value=None, stop_type=StopType.ERROR)``: the first capture as an integer
  - ``float_re(state, *, pattern, digits, value=None, stop_type=StopType.ERROR)``: the first capture as a float rounded to ``digits``
  - ``timestamp_re(state, *, pattern, parse=None, value=None, stop_type=StopType.ERROR)``: the first capture as a Unix timestamp
  - ``float_and_timestamp_re(state, *, pattern, digits, parse=None, value=None, stop_type=StopType.ERROR)``: a dict with the timestamp ``t`` (first capture) and the
    float ``v`` (second capture)
  - ``custom_re(state, *, pattern, parse, groups=1, value=None, stop_type=StopType.ERROR)``: the first ``groups`` captures passed to ``parse``; its result is the data

Behavior:

  - Unlike the conversion steps they read ``value`` or ``state.buffer``, not ``state.data``, so a pipeline started with ``has_buffer=True`` can run several
    extractions on the same payload.
  - The pattern is searched anywhere in the text, not anchored.
  - Without ``parse`` a timestamp is read as a UTC ``YYMMDDhhmmss`` time.
  - A failed match or conversion raises ``PipelineStop`` with ``stop_type``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

# OWN MODULES
from core.utils_time import utc_timestr_to_timestamp

from .steps_base import PipelineState, PipelineStop, StopType

# Default timestamp layout (YYMMDDhhmmss, UTC) when no `parse` callable is given.
COMPACT_TIMESTAMP = "%y%m%d%H%M%S"


# =============================================================================
# STEPS
# =============================================================================
def int_re(state: PipelineState, *, pattern: str | re.Pattern[str], value: Any = None, stop_type: StopType = StopType.ERROR) -> None:
  """Write the first capture of the pattern as an integer to state.data.

  Args:
    state: State whose buffer is read and whose data is replaced.
    pattern: Regular expression with at least one capture group.
    value: Text used instead of state.buffer.
    stop_type: Stop type used when the match or the conversion fails.

  Raises:
    PipelineStop: The input is not text, the pattern does not match, or the capture is not an integer.
  """
  match = _match(state, pattern, value, 1, "int_re", stop_type)
  try:
    state.data = int(match.group(1))
  except (TypeError, ValueError):
    raise PipelineStop(f"int_re conversion failed, raw={match.group(1)!r}", stop_type) from None


def float_re(state: PipelineState, *, pattern: str | re.Pattern[str], digits: int, value: Any = None, stop_type: StopType = StopType.ERROR) -> None:
  """Write the first capture of the pattern as a rounded float to state.data.

  Args:
    state: State whose buffer is read and whose data is replaced.
    pattern: Regular expression with at least one capture group.
    digits: Decimal places of the result.
    value: Text used instead of state.buffer.
    stop_type: Stop type used when the match or the conversion fails.

  Raises:
    PipelineStop: The input is not text, the pattern does not match, or the capture is not numeric.
  """
  match = _match(state, pattern, value, 1, "float_re", stop_type)
  try:
    state.data = round(float(match.group(1)), digits)
  except (TypeError, ValueError):
    raise PipelineStop(f"float_re conversion failed, raw={match.group(1)!r}", stop_type) from None


def timestamp_re(
  state: PipelineState,
  *,
  pattern: str | re.Pattern[str],
  parse: Callable[[str], float] | None = None,
  value: Any = None,
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Write the first capture of the pattern as a Unix timestamp to state.data.

  Args:
    state: State whose buffer is read and whose data is replaced.
    pattern: Regular expression with at least one capture group.
    parse: Converts the captured text to a timestamp; without it the text is read as a UTC ``YYMMDDhhmmss`` time.
    value: Text used instead of state.buffer.
    stop_type: Stop type used when the match or the conversion fails.

  Raises:
    PipelineStop: The input is not text, the pattern does not match, or the timestamp cannot be parsed.
  """
  match = _match(state, pattern, value, 1, "timestamp_re", stop_type)
  try:
    state.data = parse(match.group(1)) if parse else utc_timestr_to_timestamp(match.group(1), COMPACT_TIMESTAMP)
  except (TypeError, ValueError, OverflowError):
    raise PipelineStop(f"timestamp_re conversion failed, raw={match.group(1)!r}", stop_type) from None


def float_and_timestamp_re(
  state: PipelineState,
  *,
  pattern: str | re.Pattern[str],
  digits: int,
  parse: Callable[[str], float] | None = None,
  value: Any = None,
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Write a dict with a timestamp ``t`` and a float ``v`` to state.data, taken from the first and second capture.

  Args:
    state: State whose buffer is read and whose data is replaced.
    pattern: Regular expression with at least two capture groups: the time, then the number.
    digits: Decimal places of the number.
    parse: Converts the first capture to a timestamp; without it the text is read as a UTC ``YYMMDDhhmmss`` time.
    value: Text used instead of state.buffer.
    stop_type: Stop type used when the match or a conversion fails.

  Raises:
    PipelineStop: The input is not text, the pattern does not match, or a capture cannot be converted.
  """
  match = _match(state, pattern, value, 2, "float_and_timestamp_re", stop_type)
  try:
    timestamp = parse(match.group(1)) if parse else utc_timestr_to_timestamp(match.group(1), COMPACT_TIMESTAMP)
    number = round(float(match.group(2)), digits)
  except (TypeError, ValueError, OverflowError):
    raise PipelineStop(f"float_and_timestamp_re conversion failed, raw={match.groups()[:2]!r}", stop_type) from None
  state.data = {"t": timestamp, "v": number}


def custom_re(
  state: PipelineState,
  *,
  pattern: str | re.Pattern[str],
  parse: Callable[..., Any],
  groups: int = 1,
  value: Any = None,
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Pass the first captures of the pattern to a parser and write its result to state.data.

  Args:
    state: State whose buffer is read and whose data is replaced.
    pattern: Regular expression with at least ``groups`` capture groups.
    parse: Called with the first ``groups`` captures as separate text arguments; a capture that did not take part is None.
    groups: Number of captures passed to the parser.
    value: Text used instead of state.buffer.
    stop_type: Stop type used when the match fails or the parser raises.

  Raises:
    PipelineStop: The input is not text, the pattern does not match, or the parser raises an exception.
  """
  match = _match(state, pattern, value, groups, "custom_re", stop_type)
  texts = match.groups()[:groups]
  try:
    state.data = parse(*texts)
  except Exception as error:  # pylint: disable=broad-exception-caught
    raw = ",".join(str(text) for text in texts)
    raise PipelineStop(f"custom_re conversion failed, raw={raw}, reason={error}", stop_type) from None


# =============================================================================
# HELPERS
# =============================================================================
def _match(state: PipelineState, pattern: str | re.Pattern[str], value: Any, groups: int, name: str, stop_type: StopType) -> re.Match[str]:
  """Search the pattern in the input text and check the number of capture groups.

  Args:
    state: State whose buffer is read.
    pattern: Regular expression to search.
    value: Text used instead of state.buffer.
    groups: Minimum number of capture groups the pattern must have.
    name: Name of the calling step, used in the error message.
    stop_type: Stop type used when the match fails.

  Returns:
    re.Match[str]: The first match.

  Raises:
    PipelineStop: The input is not text, or the pattern does not match or has too few capture groups.
  """
  source = state.buffer if value is None else value
  if not isinstance(source, str):
    raise PipelineStop(f"{name} requires text input", stop_type)
  match = re.search(pattern, source)
  if match is None or len(match.groups()) < groups:
    raise PipelineStop(f"{name} pattern did not match: {pattern}", stop_type)
  return match
