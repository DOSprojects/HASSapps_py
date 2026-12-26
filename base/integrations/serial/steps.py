"""Serial steps: pipeline steps for serial connections.

``write_bytes`` sends the pipeline data and leaves it unchanged. ``read_line`` reads one line and replaces the data with it, without the line ending.

Public API:

  - ``write_bytes(*, connection, state, timeout=5, stop_type=StopType.ERROR)``: write the pipeline data to the port; text is sent as UTF-8
  - ``read_line(*, connection, state, timeout=5, stop_type=StopType.ERROR)``: read one line from the port and replace the pipeline data with its text
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

# OWN MODULES
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

from .serial import SerialConnection, SerialError


# =============================================================================
# PIPELINE STEPS
# =============================================================================
async def write_bytes(
  *,
  connection: SerialConnection,
  state: PipelineState,
  timeout: float = 5,  # noqa: ASYNC109
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Write the pipeline data to the port; text is sent as UTF-8.

  Args:
    connection (SerialConnection): Serial connection to write to.
    state (PipelineState): Pipeline state whose data is sent.
    timeout (float): Seconds to wait for the write.
    stop_type (StopType): Stop type when the data is not bytes or text, or the write fails.

  Raises:
    PipelineStop: When the data has the wrong type or the write fails.
  """
  data = state.data
  if isinstance(data, str):
    data = data.encode("utf-8")
  if not isinstance(data, bytes):
    raise PipelineStop(f"serial write needs bytes or text as data, got {type(state.data).__name__}", stop_type)
  try:
    await connection.write(data, timeout=timeout)
  except SerialError as error:
    raise PipelineStop(str(error), stop_type) from error


async def read_line(
  *,
  connection: SerialConnection,
  state: PipelineState,
  timeout: float = 5,  # noqa: ASYNC109
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Read one line from the port and replace the pipeline data with its text.

  Args:
    connection (SerialConnection): Serial connection to read from.
    state (PipelineState): Pipeline state that receives the line.
    timeout (float): Seconds to wait for a full line.
    stop_type (StopType): Stop type when the read fails.

  Raises:
    PipelineStop: When the read fails or times out.
  """
  try:
    line = await connection.read_line(timeout=timeout)
  except SerialError as error:
    raise PipelineStop(str(error), stop_type) from error
  state.data = line.rstrip(b"\r\n").decode("utf-8", errors="replace")
