"""Timeseries steps: pipeline steps for timeseries connections.

``write_data`` queues the pipeline data as the fields of one point and leaves the data unchanged. ``read_data`` runs a query and replaces the data
with the rows.

Public API:

  - ``write_data(*, timeseries, measurement, state, tags=None, stop_type=StopType.ERROR)``: queue the pipeline data, a dict of field values, as one point
  - ``read_data(*, timeseries, query, state, timeout=5, limit=1000, stop_type=StopType.ERROR)``: run a query and replace the pipeline data with the rows
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from collections.abc import Mapping

# OWN MODULES
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

from .timeseries import Point, Timeseries, TimeseriesError


# =============================================================================
# PIPELINE STEPS
# =============================================================================
def write_data(
  *,
  timeseries: Timeseries,
  measurement: str,
  state: PipelineState,
  tags: Mapping[str, str] | None = None,
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Queue the pipeline data, a dict of field values, as one point.

  The write returns before the server answers; the connection sends it in a later batch.

  Args:
    timeseries (Timeseries): Connection to write to.
    measurement (str): Series name.
    state (PipelineState): Pipeline state whose data holds the field values.
    tags (Mapping[str, str] | None): Optional indexed string labels.
    stop_type (StopType): Stop type when the data or the point is invalid.

  Raises:
    PipelineStop: When the data is not a mapping or the point is invalid.
  """
  if not isinstance(state.data, Mapping):
    raise PipelineStop(f"timeseries write needs a dict of fields as data, got {type(state.data).__name__}", stop_type)
  try:
    point = Point(measurement, dict(state.data), dict(tags or {}))
  except ValueError as error:
    raise PipelineStop(str(error), stop_type) from error
  timeseries.write(point)


async def read_data(
  *,
  timeseries: Timeseries,
  query: str,
  state: PipelineState,
  timeout: float = 5,  # noqa: ASYNC109
  limit: int = 1000,
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Run a query and replace the pipeline data with the rows.

  Args:
    timeseries (Timeseries): Connection to query.
    query (str): Query text in the backend's language, for example Flux.
    state (PipelineState): Pipeline state that receives the rows.
    timeout (float): Seconds to wait for the query.
    limit (int): Largest number of rows accepted.
    stop_type (StopType): Stop type when the query fails.

  Raises:
    PipelineStop: When the query fails, returns more than ``limit`` rows or times out.
  """
  try:
    rows = await asyncio.wait_for(timeseries.query(query, limit=limit), timeout)
  except (TimeseriesError, TimeoutError) as error:
    raise PipelineStop(f"timeseries query on {timeseries.name} failed: {str(error) or 'timed out'}", stop_type) from error
  state.data = rows
