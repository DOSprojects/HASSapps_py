"""Modbus steps: pipeline steps for Modbus reads and writes.

These helpers translate transport failures and invalid data into pipeline stop events.

Public API:

  - ``read_buffer(*, conn, fc, first, last, state, stop_type=StopType.ERROR)``: read registers and place their big-endian bytes in the pipeline state
  - ``write_data(*, conn, fc, addr, state, stop_type=StopType.ERROR)``: validate and write register data from the pipeline state
  - ``write_bool(*, conn, addr, state, stop_type=StopType.ERROR)``: validate and write a boolean pipeline value to a coil
  - ``registers_text(buffer, first)``: the registers of a polled buffer as text for a debug log line
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from core.utils import is_number
from modules.steps.steps_base import PipelineState, PipelineStop, StopType, report_link

from .modbus import Connection, ModbusError


@contextmanager
def _link_health(state: PipelineState, conn: Connection) -> Iterator[None]:
  """Report one Modbus request to the engine health as link ``modbus:<host>:<port>``.

  The retries and reconnects the connection counted during the request are reported, then ``ok`` or ``fail``. A failure of a
  connection that was already failing is marked ``repeated``.

  Args:
    state: State of the run.
    conn: Connection used by the request.

  Raises:
    ModbusError: Re-raised after it is reported.
  """
  link = f"modbus:{conn.host}:{conn.port}"
  before = conn.counters()
  was_failing = conn.failing
  try:
    yield
  except ModbusError as error:
    error.repeated = was_failing
    conn.failing = True
    _report(state, conn, link, before)
    report_link(state, link, "fail", str(error)[:300])
    raise
  conn.failing = False
  _report(state, conn, link, before)
  report_link(state, link, "ok")


def _stop_type(stop_type: StopType, error: ModbusError) -> StopType:
  """Log a repeated failure softly: the first failure and the recovery are the only error lines."""
  return StopType.SOFT if stop_type == StopType.ERROR and error.repeated else stop_type


def _report(state: PipelineState, conn: Connection, link: str, before: dict[str, int]) -> None:
  """Report the retries and reconnects counted by the connection since ``before``."""
  after = conn.counters()
  for _ in range(after["retry"] - before["retry"]):
    report_link(state, link, "retry")
  for _ in range(after["reconn"] - before["reconn"]):
    report_link(state, link, "reconnect")


async def read_buffer(
  *,
  conn: Connection,
  fc: int,
  first: int,
  last: int,
  state: PipelineState,
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Read registers and place their big-endian bytes in pipeline state.

  Args:
    conn: Modbus connection.
    fc: Modbus function code.
    first: First register address.
    last: Inclusive last register address.
    state: Pipeline state object.
    stop_type: Pipeline stop classification for failure.

  Raises:
    PipelineStop: The request failed.
  """
  state.buffer = None
  state.buffer_pos = 0
  try:
    with _link_health(state, conn):
      registers = await conn.read_registers(fc, first, last)
  except ModbusError as error:
    raise PipelineStop(f"Modbus poll failed fc={fc} {first}..{last}: {error}", _stop_type(stop_type, error)) from error
  state.buffer = b"".join(register.to_bytes(2, "big") for register in registers)
  state.buffer_pos = 0


def registers_text(buffer: Any, first: int) -> str:
  """Format a polled buffer as ``address=hex`` pairs, one per 16-bit register.

  Args:
    buffer: Big-endian register bytes of a poll, as placed in ``state.buffer`` by ``read_buffer``.
    first: Address of the first register.

  Returns:
    str: The registers as ``address=hex``, or an empty text when the buffer holds no bytes.
  """
  if not isinstance(buffer, (bytes, bytearray)):
    return ""
  return " ".join(f"{first + index // 2}={buffer[index:index + 2].hex()}" for index in range(0, len(buffer) - 1, 2))


async def write_data(
  *,
  conn: Connection,
  fc: int,
  addr: int,
  state: PipelineState,
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Validate and write register data from pipeline state.

  Args:
    conn: Modbus connection.
    fc: Modbus function code.
    addr: Modbus address.
    state: Pipeline state object.
    stop_type: Pipeline stop classification for failure.

  Raises:
    PipelineStop: The data is not an integer 0..65535 (fc 6) or a list of register words (fc 16), or the write failed.
  """
  data: Any = state.data
  valid = (fc == 6 and is_number(data, integer=True, minimum=0, maximum=0xFFFF)) or (
    fc == 16 and isinstance(data, list) and all(isinstance(value, int) and 0 <= value <= 0xFFFF for value in data)
  )
  if not valid:
    raise PipelineStop(
      f"write_data fc={fc} needs an integer 0..65535 (fc 6) or a list of register words (fc 16), got {data!r}",
      stop_type,
    )
  try:
    with _link_health(state, conn):
      await conn.write_registers(addr, data)
  except ModbusError as error:
    raise PipelineStop(f"Modbus write failed fc={fc} {addr}: {error}", _stop_type(stop_type, error)) from error


async def write_bool(
  *,
  conn: Connection,
  addr: int,
  state: PipelineState,
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Validate and write a boolean pipeline value to a Modbus coil.

  Args:
    conn: Modbus connection.
    addr: Modbus address.
    state: Pipeline state object.
    stop_type: Pipeline stop classification for failure.

  Raises:
    PipelineStop: The data is not a bool, or the write failed.
  """
  if not isinstance(state.data, bool):
    raise PipelineStop(f"write_bool needs a bool, got {state.data!r}", stop_type)
  try:
    with _link_health(state, conn):
      await conn.write_coil(addr, state.data)
  except ModbusError as error:
    raise PipelineStop(f"Modbus coil write failed {addr}: {error}", _stop_type(stop_type, error)) from error


# =============================================================================
# GLOBALS
# =============================================================================
