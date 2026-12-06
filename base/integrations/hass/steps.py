"""
Home Assistant pipeline steps.

Provides pipeline operations that publish values through the configured Home Assistant client.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import threading
import time
from typing import Any

from modules.steps.steps_base import PipelineState, PipelineStop, StopType


# =============================================================================
# PIPELINE STEPS
# =============================================================================
def get_state(state: PipelineState, *, entity_id: str) -> None:
  """Replace the pipeline value with the state of a Home Assistant entity.

  Args:
    state: Pipeline state whose data is replaced by the raw state value, usually text.
    entity_id: Home Assistant entity ID to read.

  Raises:
    PipelineStop: ERROR when Home Assistant is not configured, SOFT when the entity does not exist."""
  client = state.context.get("hass")
  if client is None:
    raise PipelineStop("Home Assistant integration is not configured", StopType.ERROR)
  cached = client.get_state(entity_id)
  if cached is None:
    raise PipelineStop(f"Entity {entity_id} not found", StopType.SOFT)
  state.data = cached.get("state")


def set_sensor(state: PipelineState, *, entity_id: str) -> None:
  """Publish the pipeline value to a Home Assistant entity.

  Args:
    state: Pipeline state containing the value and integration context.
    entity_id: Home Assistant entity ID to update.

  Raises:
    PipelineStop: When the value is missing or Home Assistant is not configured."""
  if state.data is None:
    raise PipelineStop(f"No value for {entity_id}", StopType.SILENT)
  client = state.context.get("hass")
  if client is None:
    raise PipelineStop("Home Assistant integration is not configured", StopType.ERROR)
  client.set_state(entity_id, state.data)


def set_sensor_attr(state: PipelineState, *, entity_id: str) -> None:
  """Publish ``data["state"]`` and the attributes in ``data["attr"]`` to a Home Assistant entity.

  Without a ``state`` value the entity keeps its cached state and only the attributes change.

  Args:
    state: Pipeline state whose data is a mapping with ``state`` and ``attr``.
    entity_id: Home Assistant entity ID to update.

  Raises:
    PipelineStop: When data is not a mapping, Home Assistant is not configured, or there is no state to keep."""
  if not isinstance(state.data, dict):
    raise PipelineStop(f"set_sensor_attr needs a dictionary with 'state' and 'attr', got {state.data!r}", StopType.ERROR)
  client = state.context.get("hass")
  if client is None:
    raise PipelineStop("Home Assistant integration is not configured", StopType.ERROR)
  value = state.data.get("state")
  if value is None:
    cached = client.get_state(entity_id)
    if cached is None:
      raise PipelineStop(f"Entity {entity_id} not found for sensor update", StopType.ERROR)
    value = cached.get("state")
  client.set_state(entity_id, value, attributes=state.data.get("attr") or {})


def set_binary_sensor(state: PipelineState, *, entity_id: str) -> None:
  """Publish a boolean pipeline value as ``on`` or ``off`` to a Home Assistant entity.

  Args:
    state: Pipeline state whose data is a bool.
    entity_id: Home Assistant entity ID to update.

  Raises:
    PipelineStop: When the value is no bool or Home Assistant is not configured."""
  if not isinstance(state.data, bool):
    raise PipelineStop(f"set_binary_sensor needs a bool, got {state.data!r}; use to_bool first", StopType.ERROR)
  client = state.context.get("hass")
  if client is None:
    raise PipelineStop("Home Assistant integration is not configured", StopType.ERROR)
  client.set_state(entity_id, "on" if state.data else "off")


_LAST_REFRESH: dict[str, float] = {}
_REFRESH_LOCK = threading.Lock()


def set_refresh(state: PipelineState, *, entity_id: str) -> None:
  """Replace the pipeline value with the seconds since this step last ran for the entity and publish it.

  Args:
    state: Pipeline state whose data is replaced.
    entity_id: Home Assistant entity ID to update.

  Raises:
    PipelineStop: Silent on the first run after a start, which only stores the time."""
  now = time.monotonic()
  with _REFRESH_LOCK:
    previous = _LAST_REFRESH.get(entity_id)
    _LAST_REFRESH[entity_id] = now
  if previous is None:
    raise PipelineStop(f"First refresh of {entity_id}", StopType.SILENT)
  state.data = round(now - previous, 1)
  set_sensor(state, entity_id=entity_id)


def set_timestamp(state: PipelineState, *, prefix: str) -> None:
  """Publish the pipeline value to ``<prefix>_timestamp`` and the seconds since the previous run to ``<prefix>_refresh``.

  Args:
    state: Pipeline state; its data is kept.
    prefix: Entity ID without suffix, for example ``sensor.pws``.

  Raises:
    PipelineStop: When the timestamp cannot be published. The first refresh only stores the time and stops silently."""
  set_sensor(state, entity_id=f"{prefix}_timestamp")
  data: Any = state.data
  try:
    set_refresh(state, entity_id=f"{prefix}_refresh")
  finally:
    state.data = data
