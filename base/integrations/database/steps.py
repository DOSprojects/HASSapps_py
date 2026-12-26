"""Database steps: run parameterized database statements as pipeline steps.

The steps run a statement on a connection. The pipeline data supplies the parameters: a list or tuple fills ``?`` placeholders, a dict fills
named placeholders, and ``None`` means no parameters.

Public API:

  - ``write_data(*, database, sql, state, timeout=5, stop_type=StopType.ERROR)``: run a write statement with the pipeline data as parameters
  - ``read_data(*, database, sql, state, timeout=5, limit=1000, max_bytes=1048576, stop_type=StopType.ERROR)``: run a query with the pipeline data as
    parameters and replace the data with the rows
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

# OWN MODULES
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

from .database import Database, DatabaseError


# =============================================================================
# PIPELINE STEPS
# =============================================================================
async def write_data(
  *,
  database: Database,
  sql: str,
  state: PipelineState,
  timeout: float = 5,  # noqa: ASYNC109
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Run a write statement with the pipeline data as parameters.

  The pipeline data is left unchanged, so later steps still see it.

  Args:
    database (Database): Connection to write to.
    sql (str): Parameterized statement; values belong in the parameters, never in the text.
    state (PipelineState): Pipeline state whose data supplies the parameters.
    timeout (float): Seconds to wait for the statement.
    stop_type (StopType): Stop type when the parameters are invalid or the statement fails.

  Raises:
    PipelineStop: When the parameters are invalid, the statement fails or times out.
  """
  params = _parameters(state.data, stop_type)
  try:
    await asyncio.wait_for(database.execute(sql, params, timeout=timeout), timeout)
  except (DatabaseError, TimeoutError) as error:
    raise PipelineStop(f"database write on {database.name} failed: {str(error) or 'timed out'}", stop_type) from error


async def read_data(
  *,
  database: Database,
  sql: str,
  state: PipelineState,
  timeout: float = 5,  # noqa: ASYNC109
  limit: int = 1000,
  max_bytes: int = 1_048_576,
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Run a query with the pipeline data as parameters and replace the data with the rows.

  Args:
    database (Database): Connection to read from.
    sql (str): Parameterized query; values belong in the parameters, never in the text.
    state (PipelineState): Pipeline state whose data supplies the parameters and receives the rows.
    timeout (float): Seconds to wait for the query.
    limit (int): Largest number of rows accepted.
    max_bytes (int): Largest accepted size of the text and binary values of all rows together.
    stop_type (StopType): Stop type when the parameters are invalid or the query fails.

  Raises:
    PipelineStop: When the parameters are invalid, the query fails, returns more than ``limit`` rows or ``max_bytes`` of data, or times out.
  """
  params = _parameters(state.data, stop_type)
  try:
    rows = await asyncio.wait_for(database.query(sql, params, timeout=timeout, limit=limit, max_bytes=max_bytes), timeout)
  except (DatabaseError, TimeoutError) as error:
    raise PipelineStop(f"database read on {database.name} failed: {str(error) or 'timed out'}", stop_type) from error
  state.data = rows


# =============================================================================
# HELPERS
# =============================================================================
def _parameters(data: Any, stop_type: StopType) -> Sequence[Any] | Mapping[str, Any]:
  """Return the pipeline data as statement parameters, or stop when it has another shape."""
  if data is None:
    return ()
  if isinstance(data, Mapping):
    return data
  if isinstance(data, list | tuple):
    return tuple(data)
  raise PipelineStop(f"database steps need a list, tuple, dict or None as parameters, got {type(data).__name__}", stop_type)
