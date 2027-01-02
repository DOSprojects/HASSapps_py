"""Entity store: the cache base of the entity backends and the ``state_changed`` payload.

Public API:

  - ``EntityStore``: base of the backends that cache entity records (``HomeAssistantClient`` and ``Mem``), over a ``_states`` dict with one record per entity ID:

    - ``get_state``, ``get_states(domain=None)``: copies of the records
    - ``peek_state``: the cached record itself, to read only; ``Entities`` uses it to avoid a copy
    - ``entity_exists``: whether an entity ID is cached
  - ``state_changed_data(entity_id, old_state, new_state, metadata)``: build the ``state_changed`` payload, the same for every backend.

Events:

  - ``state_changed``: every backend publishes it on the engine bus, so ``TrigState`` works for any of them. The payload keys are:

    - ``entity``, ``entity_id``: the entity that changed
    - ``old``, ``new``: the state values, None for a new or removed entity
    - ``old_state``, ``new_state``: the full records
    - ``attributes``: the attributes of the new record
    - ``metadata``: origin information, for example ``{"origin": "mem"}``

Behavior:

  - A ``EntityStore`` subclass creates ``_states`` in its own ``__init__``. Its ``get_state`` and ``get_states`` return deep copies, so a caller cannot change
    the cache; the domain filter matches the prefix ``<domain>.``.
  - The router that reads and writes through the backends is ``core.entities``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import copy
from typing import Any


# =============================================================================
# STORE CLASS
# =============================================================================
class EntityStore:
  """Cache of entity records with lookups by entity ID and domain.

  Attributes:
    _states: Internal. Entity record per entity ID; a subclass creates it in its own ``__init__``.
  """

  _states: dict[str, dict[str, Any]]

  def get_state(self, entity_id: str) -> dict[str, Any] | None:
    """Return a copy of one cached entity record.

    Args:
      entity_id: Entity ID to look up.

    Returns:
      dict[str, Any] | None: Cached record, or None when it is unknown.
    """
    state = self._states.get(entity_id)
    return None if state is None else copy.deepcopy(state)

  def peek_state(self, entity_id: str) -> dict[str, Any] | None:
    """Return the cached entity record itself, without a copy; the caller must not change it.

    Args:
      entity_id: Entity ID to look up.

    Returns:
      dict[str, Any] | None: Cached record, or None when it is unknown.
    """
    return self._states.get(entity_id)

  def get_states(self, domain: str | None = None) -> dict[str, dict[str, Any]]:
    """Return copies of cached entity records, optionally limited to a domain.

    Args:
      domain: Entity domain prefix to filter, for example ``sensor`` or ``mem``, or None for all domains.

    Returns:
      dict[str, dict[str, Any]]: Records keyed by entity ID.
    """
    prefix = None if domain is None else f"{domain}."
    return {key: copy.deepcopy(value) for key, value in self._states.items() if prefix is None or key.startswith(prefix)}

  def entity_exists(self, entity_id: str) -> bool:
    """Check whether an entity ID is present in the cache.

    Args:
      entity_id: Entity ID in domain.object format.

    Returns:
      bool: True when the entity is cached.
    """
    return entity_id in self._states


# =============================================================================
# EVENT DATA FUNCTION
# =============================================================================
def state_changed_data(entity_id: str, old_state: dict[str, Any] | None, new_state: dict[str, Any] | None, metadata: dict[str, Any]) -> dict[str, Any]:
  """Build the payload of a ``state_changed`` event, the same for every backend.

  Args:
    entity_id: Entity that changed.
    old_state: Record before the change, or None for a new entity.
    new_state: Record after the change, or None for a removed entity.
    metadata: Origin information, for example ``{"origin": "mem"}``.

  Returns:
    dict[str, Any]: ``entity`` and ``entity_id``, the state values ``old`` and ``new``, the full records ``old_state`` and ``new_state``, the ``attributes``
    of the new record and the ``metadata``.
  """
  return {
    "entity": entity_id,
    "entity_id": entity_id,
    "old": None if old_state is None else old_state.get("state"),
    "new": None if new_state is None else new_state.get("state"),
    "old_state": old_state,
    "new_state": new_state,
    "attributes": {} if new_state is None else new_state.get("attributes", {}),
    "metadata": metadata,
  }
