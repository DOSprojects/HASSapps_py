"""Home Assistant simulator: in-memory entity state for tests and demonstrations.

Provides deterministic, callback-driven entity state for tests and demonstrations without a live server.

Public API:

  - ``LibHassSim``: the in-memory entity store with connection and change callbacks.

    - ``is_connected()``: whether the simulator is connected
    - ``connect()``: mark it connected and notify its callback
    - ``disconnect()``: mark it disconnected and notify its callback
    - ``configured_entities()``: the configured entity IDs in sorted order
    - ``get_state(entity_id)``: one entity state, generating an initial value when needed
    - ``get_states()``: the current state of every configured entity
    - ``set_state(entity_id, value, *, attributes=None)``: set a value and notify the change callback when it changes
    - ``randomize()``: assign a new domain-appropriate random value to every entity
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any

OnChange = Callable[[str, Any, Any, dict[str, Any]], Any]
OnConnection = Callable[[bool], Any]


# =============================================================================
# SIMULATOR
# =============================================================================
class LibHassSim:
  """In-memory Home Assistant entity store with connection and change callbacks.

  Attributes:
    entities: Configured entity IDs mapped to normalized domains.
    states: Current values keyed by entity ID.
    attributes: Entity attributes keyed by entity ID.
    connected: Whether operations requiring Home Assistant connectivity are allowed.
  """

  def __init__(
    self,
    entities: dict[str, str] | None = None,
    *,
    rng: random.Random | None = None,
    on_change: OnChange | None = None,
    connected: bool = True,
    on_connection: OnConnection | None = None,
  ) -> None:
    """Create a simulated Home Assistant entity store.

    Args:
      entities: Mapping of entity IDs to Home Assistant domains.
      rng: Optional random generator used for initial values.
      on_change: Optional callback for state changes.
      connected: Initial connection state.
      on_connection: Optional callback for connection changes.
    """
    self.entities = {str(entity_id): str(domain).replace("-", "_") for entity_id, domain in (entities or {}).items()}
    self.states: dict[str, Any] = {}
    self.attributes: dict[str, dict[str, Any]] = {}
    self.rng = rng or random.Random()
    self.on_change = on_change
    self.connected = connected
    self.on_connection = on_connection

  def is_connected(self) -> bool:
    """Report whether the simulator is connected.

    Returns:
      bool: Current connection state.
    """
    return self.connected

  def connect(self) -> None:
    """Mark the simulator connected and notify its callback."""
    self._set_connected(True)

  def disconnect(self) -> None:
    """Mark the simulator disconnected and notify its callback."""
    self._set_connected(False)

  def configured_entities(self) -> list[str]:
    """Return configured entity IDs in sorted order.

    Returns:
      list[str]: Configured entity IDs.
    """
    return sorted(self.entities)

  def get_state(self, entity_id: str) -> dict[str, Any]:
    """Return one entity state, generating an initial value when needed.

    Args:
      entity_id: Configured entity ID to read.

    Returns:
      dict[str, Any]: Entity ID, domain, state, and copied attributes.

    Raises:
      RuntimeError: When the simulator is disconnected.
      ValueError: When the entity is not configured.
    """
    self._require_connected()
    entity_id = str(entity_id)
    if entity_id not in self.entities:
      raise ValueError(f"Entity '{entity_id}' is not configured")
    if entity_id not in self.states:
      self.states[entity_id] = self._random_value(self.entities[entity_id])
    return {
      "entity_id": entity_id,
      "domain": self.entities[entity_id],
      "state": self.states[entity_id],
      "attributes": dict(self.attributes.get(entity_id, {})),
    }

  def get_states(self) -> dict[str, dict[str, Any]]:
    """Return the current state for every configured entity.

    Returns:
      dict[str, dict[str, Any]]: State records keyed by entity ID.
    """
    return {entity_id: self.get_state(entity_id) for entity_id in self.configured_entities()}

  def set_state(self, entity_id: str, value: Any, *, attributes: dict[str, Any] | None = None) -> None:
    """Set an entity value and notify the change callback when it changes.

    Args:
      entity_id: Configured entity ID to update.
      value: New state value.
      attributes: Optional attributes to replace for the entity.

    Raises:
      RuntimeError: When the simulator is disconnected.
      ValueError: When the entity is not configured.
    """
    self._require_connected()
    entity_id = str(entity_id)
    if entity_id not in self.entities:
      raise ValueError(f"Entity '{entity_id}' is not configured")
    old = self.states.get(entity_id)
    self.states[entity_id] = value
    if attributes is not None:
      self.attributes[entity_id] = {str(key): item for key, item in attributes.items()}
    if old != value and self.on_change is not None:
      self.on_change(entity_id, old, value, dict(self.attributes.get(entity_id, {})))

  def randomize(self) -> dict[str, dict[str, Any]]:
    """Assign a new domain-appropriate random value to every entity.

    Returns:
      dict[str, dict[str, Any]]: Updated state records.
    """
    for entity_id, domain in self.entities.items():
      self.set_state(entity_id, self._random_value(domain))
    return self.get_states()

  def _set_connected(self, connected: bool) -> None:
    """Change connection state and invoke the connection callback.

    Args:
      connected: New connection state.
    """
    if self.connected == connected:
      return
    self.connected = connected
    if self.on_connection is not None:
      self.on_connection(connected)

  def _require_connected(self) -> None:
    """Raise when operations require an active simulator connection.

    Raises:
      RuntimeError: When the simulator is disconnected.
    """
    if not self.connected:
      raise RuntimeError("Home Assistant is not connected")

  def _random_value(self, domain: str) -> Any:
    """Generate a representative random value for an entity domain.

    Args:
      domain: Home Assistant domain controlling the value shape.

    Returns:
      Any: Domain-appropriate simulated state.
    """
    if domain == "binary_sensor":
      return self.rng.choice(["on", "off"])
    if domain == "sensor":
      return round(self.rng.random() * 100, 2)
    if domain in {"light", "switch", "input_boolean", "fan", "lock"}:
      return self.rng.choice(["on", "off"])
    if domain == "cover":
      return self.rng.choice(["open", "closed"])
    if domain in {"number", "input_number"}:
      return self.rng.random() * 100
    if domain == "input_select":
      return self.rng.choice(["option_a", "option_b", "option_c"])
    if domain == "climate":
      return self.rng.choice([16 + 0.5 * index for index in range(25)])
    if domain == "media_player":
      return self.rng.choice(["playing", "paused", "off"])
    return self.rng.choice(["on", "off"])
