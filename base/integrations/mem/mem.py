"""Mem: in-memory state store with change events.

``Mem`` works like the Home Assistant state cache, without Home Assistant: an app publishes a value under a tag, any app reads the latest value
at any time, and listeners are called when it changes. A change is published on the engine bus as ``state_changed``, so ``TrigState`` subscribes to a tag
like it does to a Home Assistant entity.

Public API:

  - ``Mem(engine, *, max_tags, max_bytes)``: the store. Reads and typed readers come from ``EntityStore``.

    - ``set_state(tag, value, *, attributes=None, replace=False, force=False)``: store a value and publish ``state_changed`` when it changes
    - ``get_value(tag, *, max_age=None, now=None)``: the latest value of a tag
    - ``remove_state(tag)``: forget a tag without an event; return whether it existed
  - ``start_from_config(engine, store)``: build the store from the project configuration.

Settings:

  - ``max_tags``: the most tags held (default 200).
  - ``max_bytes``: the largest value, measured as JSON text (default 1000000).

Events:

  - ``state_changed``: like Home Assistant. The payload keys are ``entity``, ``entity_id``, ``old``, ``new``, ``old_state``, ``new_state``,
    ``attributes`` and ``metadata``, where ``new`` and ``old`` are the values, ``old_state`` and ``new_state`` the full records, and
    ``metadata["origin"]`` is ``mem``.

Behavior:

  - Keeps the latest value per tag with the time of the update, so a late subscriber can read the last value, which a fire-and-forget event cannot do.
  - Keeps values that only the apps need out of Home Assistant.
  - A tag is ``mem.<name>`` with lower-case letters, digits and underscores, so it never collides with a Home Assistant entity.
  - A value is any copyable, JSON-serializable Python object, for example a payload ``{"start": ..., "step": ..., "clouds": [...]}``.
  - Call ``set_state`` from the event loop: the event queue of the engine is not thread safe.
"""
# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import copy
import datetime
import json
import re
from collections.abc import Mapping
from typing import Any, ClassVar

# OWN MODULES
from core.engine import Engine
from core.entity_store import EntityStore, state_changed_data


# =============================================================================
# STORE
# =============================================================================
class Mem(EntityStore):
  """In-memory tagged state; reads and typed readers come from ``EntityStore``, like in the Home Assistant client.

  Attributes:
    engine: Engine whose event bus receives the change events.
    max_tags: Most tags held.
    max_bytes: Largest value in bytes of JSON text.
    entity_domains: Entity domains this backend owns, so the ``Entities`` router sends ``mem.`` entities here.
    _states: Internal. State record per tag.
    _TAG: Pattern of a valid tag."""

  entity_domains = ("mem",)
  _TAG: ClassVar[re.Pattern[str]] = re.compile(r"mem\.[a-z0-9_]+")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, engine: Engine, *, max_tags: int = 200, max_bytes: int = 1_000_000) -> None:
    """Create an empty store.

    Args:
      engine: Engine whose event bus receives the change events.
      max_tags: Most tags held, at least 1.
      max_bytes: Largest value in bytes of JSON text, at least 1.

    Raises:
      ValueError: A limit is below 1."""
    if max_tags < 1 or max_bytes < 1:
      raise ValueError("mem: max_tags and max_bytes must be at least 1")
    self.engine = engine
    self.max_tags = max_tags
    self.max_bytes = max_bytes
    self._states: dict[str, dict[str, Any]] = {}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def set_state(self, tag: str, value: Any, *, attributes: Mapping[str, Any] | None = None, replace: bool = False, force: bool = False) -> bool:
    """Store a value and publish ``state_changed`` when it differs from the stored one.

    Attributes are merged into the stored ones, or replace them with ``replace``, like in Home Assistant.

    Args:
      tag: Tag of the value, ``mem.<name>``.
      value: Value to keep; it is copied.
      attributes: Attributes to merge into the stored ones.
      replace: Replace the stored attributes instead of merging.
      force: Publish the event even when value and attributes are unchanged.

    Returns:
      True when the event was published.

    Raises:
      ValueError: The tag is invalid, the value is too large or not JSON-serializable, or the tag limit is reached."""
    self._check_tag(tag)
    size = self._size(tag, value)
    if size > self.max_bytes:
      raise ValueError(f"mem {tag}: value of {size} bytes exceeds max_bytes {self.max_bytes}")
    old = self._states.get(tag)
    if old is None and len(self._states) >= self.max_tags:
      raise ValueError(f"mem {tag}: the limit of {self.max_tags} tags is reached")
    kept = {} if old is None or replace else old["attributes"]
    new_attributes = {**copy.deepcopy(kept), **copy.deepcopy(dict(attributes or {}))}
    changed = old is None or old["state"] != value or old["attributes"] != new_attributes
    record = {
      "entity_id": tag,
      "state": copy.deepcopy(value),
      "attributes": new_attributes,
      "last_updated": datetime.datetime.now(datetime.UTC).isoformat(),
    }
    self._states[tag] = record
    if not changed and not force:
      return False
    self.engine.fire_event("state_changed", state_changed_data(tag, copy.deepcopy(old), copy.deepcopy(record), {"origin": "mem"}))
    return True

  def get_value(self, tag: str, *, max_age: float | None = None, now: float | None = None) -> Any:
    """Return a copy of the value of a tag, or None when it is unknown or older than ``max_age``.

    Args:
      tag: Tag to read.
      max_age: Oldest accepted update in seconds; no age check when None.
      now: Unix time the age is measured against; the current time when None."""
    state = self.get_state(tag)
    if state is None:
      return None
    if max_age is not None:
      current = datetime.datetime.now(datetime.UTC).timestamp() if now is None else now
      if current - datetime.datetime.fromisoformat(state["last_updated"]).timestamp() > max_age:
        return None
    return state["state"]

  def remove_state(self, tag: str) -> bool:
    """Forget a tag without an event; return whether it existed."""
    return self._states.pop(tag, None) is not None

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _check_tag(self, tag: str) -> None:
    """Raise ValueError when a tag is not ``mem.<name>``."""
    if not isinstance(tag, str) or self._TAG.fullmatch(tag) is None:
      raise ValueError(f"mem: tag {tag!r} must be 'mem.' followed by lower-case letters, digits and underscores")

  @staticmethod
  def _size(tag: str, value: Any) -> int:
    """Return the size of a value in bytes of JSON text.

    Raises:
      ValueError: The value is not JSON-serializable."""
    try:
      return len(json.dumps(value, allow_nan=False).encode())
    except (TypeError, ValueError) as error:
      raise ValueError(f"mem {tag}: value is not JSON-serializable: {error}") from error
