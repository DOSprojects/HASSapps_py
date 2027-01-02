"""Steps entities: pipeline steps for entity states.

The one set of pipeline steps for entity states. Every step goes through the ``Entities`` facade over the integrations in the pipeline context, so the entity ID
alone decides where a value lives: ``mem.<name>`` is the in-memory store, any other ID is Home Assistant.

Public API:

  - ``get_state(state, *, entity_id)``: replace the pipeline value with the state of an entity
  - ``set_state(state, *, entity_id)``: publish the pipeline value as the state of an entity
  - ``set_sensor(state, *, entity_id)``: the same as ``set_state``, named for sensor pipelines
  - ``set_sensor_attr(state, *, entity_id)``: publish ``data["state"]`` and the attributes in ``data["attr"]``
  - ``set_binary_sensor(state, *, entity_id)``: publish a boolean value as ``on`` or ``off``
  - ``set_refresh(state, *, entity_id)``: replace the pipeline value with the seconds since this step last ran for the entity and publish it
  - ``set_timestamp(state, *, prefix)``: publish the value to ``<prefix>_timestamp`` and the seconds since the previous run to ``<prefix>_refresh``

Behavior:

  - Backend failures become ``PipelineStop``: ``ERROR`` when the backend is not running or refuses the ID or value, ``SOFT`` when ``get_state`` finds no entity,
    ``SILENT`` when ``set_state`` has no value.
  - ``set_sensor_attr`` keeps the cached state when ``data`` holds no ``state``, and stops with ``ERROR`` when data is not a mapping or there is no state to keep.
  - ``set_binary_sensor`` needs a bool; use ``to_bool`` first.
  - ``set_refresh`` stops silently on its first run after a start, which only stores the time; ``set_timestamp`` keeps ``state.data``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from core.entities import Entities
from core.utils_time import now_monotonic

# OWN MODULES
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

__all__ = ["get_state", "set_binary_sensor", "set_refresh", "set_sensor", "set_sensor_attr", "set_state", "set_timestamp"]


# =============================================================================
# PIPELINE STEPS
# =============================================================================
def get_state(state: PipelineState, *, entity_id: str) -> None:
  """Replace the pipeline value with the state of an entity.

  Args:
    state: Pipeline state whose data is replaced by the state value.
    entity_id: ``mem.<name>`` for the in-memory store, otherwise a Home Assistant entity ID.

  Raises:
    PipelineStop: ERROR when the backend of the entity is not running, SOFT when the entity is unknown.
  """
  record = _call(state, lambda entities: entities.get_state(entity_id))
  if record is None:
    raise PipelineStop(f"Entity {entity_id} not found", StopType.SOFT)
  state.data = record.get("state")


def set_state(state: PipelineState, *, entity_id: str) -> None:
  """Publish the pipeline value as the state of an entity.

  Args:
    state: Pipeline state containing the value and integration context.
    entity_id: ``mem.<name>`` for the in-memory store, otherwise a Home Assistant entity ID.

  Raises:
    PipelineStop: SILENT when the value is missing, ERROR when the backend is not running or refuses the value.
  """
  if state.data is None:
    raise PipelineStop(f"No value for {entity_id}", StopType.SILENT)
  _call(state, lambda entities: entities.set_state(entity_id, state.data))


def set_sensor(state: PipelineState, *, entity_id: str) -> None:
  """Publish the pipeline value to an entity; the same as ``set_state``, named for sensor pipelines.

  Args:
    state: Pipeline state containing the value and integration context.
    entity_id: Entity ID to update.

  Raises:
    PipelineStop: When the value is missing or the backend is not running.
  """
  set_state(state, entity_id=entity_id)


def set_sensor_attr(state: PipelineState, *, entity_id: str) -> None:
  """Publish ``data["state"]`` and the attributes in ``data["attr"]`` to an entity.

  Without a ``state`` value the entity keeps its cached state and only the attributes change.

  Args:
    state: Pipeline state whose data is a mapping with ``state`` and ``attr``.
    entity_id: Entity ID to update.

  Raises:
    PipelineStop: When data is not a mapping, the backend is not running, or there is no state to keep.
  """
  data = state.data
  if not isinstance(data, dict):
    raise PipelineStop(f"set_sensor_attr needs a dictionary with 'state' and 'attr', got {data!r}", StopType.ERROR)

  def write(entities: Entities) -> None:
    """Write the sensor state, keeping the cached state when the data holds none.

    Args:
      entities: Entity facade to write through.

    Raises:
      PipelineStop: The entity is unknown and the data holds no state.
    """
    value = data.get("state")
    if value is None:
      cached = entities.get_state(entity_id)
      if cached is None:
        raise PipelineStop(f"Entity {entity_id} not found for sensor update", StopType.ERROR)
      value = cached.get("state")
    entities.set_state(entity_id, value, attributes=data.get("attr") or {})

  _call(state, write)


def set_binary_sensor(state: PipelineState, *, entity_id: str) -> None:
  """Publish a boolean pipeline value as ``on`` or ``off`` to an entity.

  Args:
    state: Pipeline state whose data is a bool.
    entity_id: Entity ID to update.

  Raises:
    PipelineStop: When the value is no bool or the backend is not running.
  """
  if not isinstance(state.data, bool):
    raise PipelineStop(f"set_binary_sensor needs a bool, got {state.data!r}; use to_bool first", StopType.ERROR)
  value = "on" if state.data else "off"
  _call(state, lambda entities: entities.set_state(entity_id, value))


_LAST_REFRESH: dict[str, float] = {}
_REFRESH_LOCK = threading.Lock()


def set_refresh(state: PipelineState, *, entity_id: str) -> None:
  """Replace the pipeline value with the seconds since this step last ran for the entity and publish it.

  Args:
    state: Pipeline state whose data is replaced.
    entity_id: Entity ID to update.

  Raises:
    PipelineStop: Silent on the first run after a start, which only stores the time.
  """
  now = now_monotonic()
  with _REFRESH_LOCK:
    previous = _LAST_REFRESH.get(entity_id)
    _LAST_REFRESH[entity_id] = now
  if previous is None:
    raise PipelineStop(f"First refresh of {entity_id}", StopType.SILENT)
  state.data = round(now - previous, 1)
  set_state(state, entity_id=entity_id)


def set_timestamp(state: PipelineState, *, prefix: str) -> None:
  """Publish the pipeline value to ``<prefix>_timestamp`` and the seconds since the previous run to ``<prefix>_refresh``.

  Args:
    state: Pipeline state; its data is kept.
    prefix: Entity ID without suffix, for example ``sensor.pws``.

  Raises:
    PipelineStop: When the timestamp cannot be published. The first refresh only stores the time and stops silently.
  """
  set_state(state, entity_id=f"{prefix}_timestamp")
  data: Any = state.data
  try:
    set_refresh(state, entity_id=f"{prefix}_refresh")
  finally:
    state.data = data


# =============================================================================
# LOCAL HELPERS
# =============================================================================
def _call(state: PipelineState, action: Callable[[Entities], Any]) -> Any:
  """Run an action on the facade over the pipeline context and turn backend failures into pipeline stops.

  Args:
    state: Pipeline state whose context the facade reads.
    action: Callable that receives the facade.

  Returns:
    Any: The result of the action.

  Raises:
    PipelineStop: ERROR when a backend is not running or refuses the entity ID or value.
  """
  try:
    return action(Entities(state.context))
  except (RuntimeError, ValueError) as error:
    raise PipelineStop(str(error), StopType.ERROR) from error
