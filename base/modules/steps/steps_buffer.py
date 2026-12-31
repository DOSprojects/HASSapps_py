"""Steps buffer: dictionary and big-endian byte-buffer processors.

These processors select payload values and decode integer fields while advancing ``PipelineState.buffer_pos``.

Public API:

  - ``init_buffer(state, value=None)``: set the buffer (``state.data`` when ``value`` is None) and reset the read position
  - ``dict_get(state, *, key, stop_type=StopType.ERROR)``: select a key from the buffer, or from the data when the buffer is not a mapping, into ``state.data``
  - ``set_buffer_pos(state, pos, *, stop_type=StopType.ERROR)``: set the read position from a one-based byte position
  - ``move_buffer_pos(state, n, *, stop_type=StopType.ERROR)``: move the read position by ``n`` bytes; negative moves back
  - ``read_uint16``, ``read_sint16``, ``read_uint32``, ``read_sint32`` ``(state, *, stop_type=StopType.ERROR)``: read an unsigned or signed 16-bit or 32-bit
    big-endian integer into ``state.data`` and advance the position by 2 or 4 bytes
  - ``read_uint16_scale``, ``read_sint16_scale``, ``read_uint32_scale``, ``read_sint32_scale`` ``(state, *, scale, digits, stop_type=StopType.ERROR)``: the same,
    multiplied by ``scale`` and rounded to ``digits`` decimals

Behavior:

  - The one-based position of ``set_buffer_pos`` is stored as the zero-based index ``pos - 1``; a position before the first byte raises ``PipelineStop`` with
    ``stop_type``.
  - ``dict_get`` raises ``PipelineStop`` with ``stop_type`` when the source is not a mapping or the key is absent, and a ``SILENT`` one when the value is None.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any

# OWN MODULES
from .steps_base import PipelineState, PipelineStop, StopType


# =============================================================================
# STEPS: BUFFER INITIALIZATION AND LOOKUP
# =============================================================================
def init_buffer(state: PipelineState, value: Any = None) -> None:
  """Set the buffer and reset its read position.

  Args:
    state: State whose buffer and buffer_pos are written.
    value: Buffer to use; state.data is used when None.
  """
  state.buffer = state.data if value is None else value
  state.buffer_pos = 0


def dict_get(state: PipelineState, *, key: str, stop_type: StopType = StopType.ERROR) -> None:
  """Select a key from the buffer, or from the data when the buffer is not a mapping, and write it to state.data.

  Args:
    state: State whose buffer or data is read and whose data is replaced.
    key: Key to select.
    stop_type: Stop type used when the source is not a mapping or the key is absent.

  Raises:
    PipelineStop: The source is not a mapping or the key is absent (stop_type), or the value is None (SILENT).
  """
  source = state.buffer if isinstance(state.buffer, dict) else state.data
  if not isinstance(source, dict) or key not in source:
    raise PipelineStop(f"Key {key} not found in payload", stop_type)
  if source[key] is None:
    raise PipelineStop(f"Key {key} has no value", StopType.SILENT)
  state.data = source[key]


def set_buffer_pos(state: PipelineState, pos: int, *, stop_type: StopType = StopType.ERROR) -> None:
  """Set the read position from a one-based byte position.

  Args:
    state: State whose buffer_pos is written, stored as the zero-based index pos - 1.
    pos: One-based byte position; the first byte is 1.
    stop_type: Stop type used when pos is below one.

  Raises:
    PipelineStop: pos is below one.
  """
  if pos < 1:
    raise PipelineStop(f"Negative buffer position: {pos}", stop_type)
  state.buffer_pos = pos - 1


def move_buffer_pos(state: PipelineState, n: int, *, stop_type: StopType = StopType.ERROR) -> None:
  """Move the read position relative to its current value.

  Args:
    state: State whose buffer_pos is adjusted.
    n: Signed number of bytes to move; negative moves back.
    stop_type: Stop type used when the move would go before the first byte.

  Raises:
    PipelineStop: The resulting position is before the first byte.
  """
  if state.buffer_pos + n < 0:
    raise PipelineStop(f"Negative buffer position: {state.buffer_pos + n + 1}", stop_type)
  state.buffer_pos += n


# =============================================================================
# STEPS: INTEGER READERS
# =============================================================================
def read_uint16(state: PipelineState, *, stop_type: StopType = StopType.ERROR) -> None:
  """Read an unsigned 16-bit big-endian integer into state.data and advance the position by 2 bytes.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    stop_type: Stop type used when fewer than 2 bytes remain or the buffer is not bytes.

  Raises:
    PipelineStop: The buffer is not bytes-like or too short.
  """
  _read(state, 2, False, stop_type)


def read_sint16(state: PipelineState, *, stop_type: StopType = StopType.ERROR) -> None:
  """Read a signed 16-bit big-endian integer into state.data and advance the position by 2 bytes.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    stop_type: Stop type used when fewer than 2 bytes remain or the buffer is not bytes.

  Raises:
    PipelineStop: The buffer is not bytes-like or too short.
  """
  _read(state, 2, True, stop_type)


def read_uint32(state: PipelineState, *, stop_type: StopType = StopType.ERROR) -> None:
  """Read an unsigned 32-bit big-endian integer into state.data and advance the position by 4 bytes.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    stop_type: Stop type used when fewer than 4 bytes remain or the buffer is not bytes.

  Raises:
    PipelineStop: The buffer is not bytes-like or too short.
  """
  _read(state, 4, False, stop_type)


def read_sint32(state: PipelineState, *, stop_type: StopType = StopType.ERROR) -> None:
  """Read a signed 32-bit big-endian integer into state.data and advance the position by 4 bytes.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    stop_type: Stop type used when fewer than 4 bytes remain or the buffer is not bytes.

  Raises:
    PipelineStop: The buffer is not bytes-like or too short.
  """
  _read(state, 4, True, stop_type)


def read_uint16_scale(state: PipelineState, *, scale: float, digits: int, stop_type: StopType = StopType.ERROR) -> None:
  """Read an unsigned 16-bit integer, multiply it by scale, and write the rounded result to state.data.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    scale: Multiplier applied to the integer.
    digits: Decimal places of the result.
    stop_type: Stop type used when the read fails.

  Raises:
    PipelineStop: The buffer is not bytes-like or too short.
  """
  _read_scale(state, 2, False, scale, digits, stop_type)


def read_sint16_scale(state: PipelineState, *, scale: float, digits: int, stop_type: StopType = StopType.ERROR) -> None:
  """Read a signed 16-bit integer, multiply it by scale, and write the rounded result to state.data.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    scale: Multiplier applied to the integer.
    digits: Decimal places of the result.
    stop_type: Stop type used when the read fails.

  Raises:
    PipelineStop: The buffer is not bytes-like or too short.
  """
  _read_scale(state, 2, True, scale, digits, stop_type)


def read_uint32_scale(state: PipelineState, *, scale: float, digits: int, stop_type: StopType = StopType.ERROR) -> None:
  """Read an unsigned 32-bit integer, multiply it by scale, and write the rounded result to state.data.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    scale: Multiplier applied to the integer.
    digits: Decimal places of the result.
    stop_type: Stop type used when the read fails.

  Raises:
    PipelineStop: The buffer is not bytes-like or too short.
  """
  _read_scale(state, 4, False, scale, digits, stop_type)


def read_sint32_scale(state: PipelineState, *, scale: float, digits: int, stop_type: StopType = StopType.ERROR) -> None:
  """Read a signed 32-bit integer, multiply it by scale, and write the rounded result to state.data.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    scale: Multiplier applied to the integer.
    digits: Decimal places of the result.
    stop_type: Stop type used when the read fails.

  Raises:
    PipelineStop: The buffer is not bytes-like or too short.
  """
  _read_scale(state, 4, True, scale, digits, stop_type)


# =============================================================================
# HELPERS
# =============================================================================
def _read(state: PipelineState, size: int, signed: bool, stop_type: StopType) -> None:
  """Read one big-endian integer at the current position into state.data and advance the position.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    size: Number of bytes to read.
    signed: Decode as a signed integer.
    stop_type: Stop type used when the read fails.

  Raises:
    PipelineStop: The buffer is not bytes-like or has fewer than size bytes left.
  """
  if not isinstance(state.buffer, (bytes, bytearray)) or state.buffer_pos + size > len(state.buffer):
    raise PipelineStop(f"Unable to read integer at position {state.buffer_pos + 1}", stop_type)
  state.data = int.from_bytes(state.buffer[state.buffer_pos : state.buffer_pos + size], "big", signed=signed)
  state.buffer_pos += size


def _read_scale(state: PipelineState, size: int, signed: bool, scale: float, digits: int, stop_type: StopType) -> None:
  """Read one big-endian integer and replace state.data with the scaled, rounded value.

  Args:
    state: State whose buffer and buffer_pos are read and whose data is replaced.
    size: Number of bytes to read.
    signed: Decode as a signed integer.
    scale: Multiplier applied to the integer.
    digits: Decimal places of the result.
    stop_type: Stop type used when the read fails.

  Raises:
    PipelineStop: The underlying read fails.
  """
  _read(state, size, signed, stop_type)
  state.data = round(state.data * scale, digits)
