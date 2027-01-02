"""Entities: read and write entity states without knowing which backend holds them.

Public API:

  - ``Entities(backends)``: the one interface for entity states, with the typed readers on top. ``backends`` is a mapping of started integrations, normally
    ``engine.integrations`` or an app state that contains it:

    - ``get_state(entity_id)``: a copy of the record, or None when the entity is unknown
    - ``get_states(domain=None)``: copies of the records of one domain, or of all running backends
    - ``entity_exists(entity_id)``: whether the backend knows the entity
    - ``set_state(entity_id, state, *, attributes=None, replace=False)``: write a state; ``attributes`` are merged unless ``replace`` is set
    - ``get_string``: the stripped state text, optionally lower case
    - ``get_float``: a finite number
    - ``get_int``: a whole number; ``3`` and ``3.0`` give 3, ``3.5`` gives None
    - ``get_bool``: True for ``on``, ``true`` and ``1``, False for ``off``, ``false`` and ``0``
    - ``get_time``: a timezone-aware time
    - ``get_timestamp``: Unix time; a plain number is taken as seconds, otherwise an ISO text is parsed
  - The parsers behind the readers are ``parse_float``, ``parse_int`` and ``parse_bool`` (``core.utils``),
    and ``iso_to_datetime`` and ``timestamp_age_sec`` (``core.utils_time``).
  - ``DEFAULT_DOMAINS``: the value ``"*"`` of ``entity_domains`` that marks the default backend.
  - ``NO_VALUE``: the state texts that mean there is no value.
  - The backends cache their records with ``EntityStore`` and publish ``state_changed`` with ``state_changed_data``, both in ``core.entity_store``.

Behavior:

  - A backend is an integration that declares the entity domains it owns in ``entity_domains``: a tuple such as ``("mem",)``, or ``"*"`` for the backend
    that takes every domain nobody claims. Home Assistant is that default backend, ``mem`` claims ``mem``.
  - Backends are looked up in the mapping on every call. A new backend needs no change here, the start order does not matter and a missing backend only
    fails the calls that need it with ``RuntimeError``.
  - The domain of an entity ID is the text before the first dot.
  - Each reader returns None when the entity is unknown, its state is empty, ``unavailable`` or ``unknown``, the state is older than the optional ``max_age``
    (seconds, from ``last_updated``; a state without a valid one is too old) or it cannot be converted. ``now`` (Unix time) replaces the current time for the
    age. The readers never raise on bad data, but a missing backend raises ``RuntimeError``.
  - ``set_state`` returns what the backend returns, and may raise ``ValueError`` when the backend refuses the entity ID or the value.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import Any

# OWN MODULES
from core.utils import parse_bool, parse_float, parse_int
from core.utils_time import iso_to_datetime, timestamp_age_sec

# =============================================================================
# GLOBALS
# =============================================================================
DEFAULT_DOMAINS = "*"
NO_VALUE = ("", "unavailable", "unknown")


# =============================================================================
# ROUTER
# =============================================================================
class Entities:
  """Read and write entity states in the backend that owns the domain of the entity ID.

  Attributes:
    backends: Mapping that holds the started integrations; those with ``entity_domains`` are the backends.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, backends: Mapping[str, Any]) -> None:
    """Create the router.

    Args:
      backends: Mapping with the started integrations, for example ``engine.integrations`` or an app state.
    """
    self.backends = backends

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # States
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def get_state(self, entity_id: str) -> dict[str, Any] | None:
    """Return a copy of the record of an entity, or None when it is unknown.

    Args:
      entity_id: Entity ID whose domain selects the backend.

    Returns:
      dict[str, Any] | None: The state record, or None.

    Raises:
      RuntimeError: No running backend owns the domain of the entity.
    """
    return self._backend(entity_id).get_state(entity_id)

  def get_states(self, domain: str | None = None) -> dict[str, dict[str, Any]]:
    """Return copies of the records of one domain, or of all running backends when the domain is None.

    Args:
      domain: Domain to read, for example ``mem``; None reads every backend.

    Returns:
      dict[str, dict[str, Any]]: State record per entity ID.

    Raises:
      RuntimeError: No running backend owns the domain.
    """
    if domain is not None:
      return self._backend_for(domain).get_states(domain)
    records: dict[str, dict[str, Any]] = {}
    for backend in self._entity_backends():
      records.update(backend.get_states())
    return records

  def entity_exists(self, entity_id: str) -> bool:
    """Check whether an entity is cached.

    Args:
      entity_id: Entity ID whose domain selects the backend.

    Returns:
      bool: True when the backend knows the entity.

    Raises:
      RuntimeError: No running backend owns the domain of the entity.
      ValueError: The entity ID is invalid for its backend.
    """
    return self._backend(entity_id).entity_exists(entity_id)

  def set_state(self, entity_id: str, state: Any, *, attributes: Mapping[str, Any] | None = None, replace: bool = False) -> Any:
    """Write an entity state to its backend.

    Args:
      entity_id: Entity ID, for example ``mem.clouds_forecast`` or ``sensor.room``.
      state: New state value; a backend may restrict its type.
      attributes: Attributes to merge into the existing ones.
      replace: Replace the existing attributes instead of merging.

    Returns:
      Any: What the backend returns: the REST response or its task for Home Assistant, whether an event was published for ``mem``.

    Raises:
      RuntimeError: No running backend owns the domain of the entity.
      ValueError: The entity ID or the value is refused by the backend.
    """
    return self._backend(entity_id).set_state(entity_id, state, attributes=attributes, replace=replace)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Typed readers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def get_string(self, entity_id: str, *, lower: bool = False, max_age: float | None = None, now: float | None = None) -> str | None:
    """Return the state text, stripped and optionally lower case.

    Args:
      entity_id: Entity to read.
      lower: Return the text in lower case.
      max_age: Oldest accepted ``last_updated`` in seconds; no age check when None.
      now: Unix time the age is measured against; the current time when None.

    Returns:
      str | None: The text, or None when the entity is unknown, has no value or is too old.

    Raises:
      RuntimeError: No running backend owns the domain of the entity.
    """
    text = self._state_text(entity_id, max_age, now)
    return text.lower() if lower and text is not None else text

  def get_float(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> float | None:
    """Return the state as a finite number.

    Args:
      entity_id: Entity to read.
      max_age: Oldest accepted ``last_updated`` in seconds; no age check when None.
      now: Unix time the age is measured against; the current time when None.

    Returns:
      float | None: The number, or None when the entity is unknown, has no value, is too old or is not a number.

    Raises:
      RuntimeError: No running backend owns the domain of the entity.
    """
    text = self._state_text(entity_id, max_age, now)
    return None if text is None else parse_float(text)

  def get_int(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> int | None:
    """Return the state as a whole number: ``3`` and ``3.0`` give 3, ``3.5`` gives None.

    Args:
      entity_id: Entity to read.
      max_age: Oldest accepted ``last_updated`` in seconds; no age check when None.
      now: Unix time the age is measured against; the current time when None.

    Returns:
      int | None: The number, or None when the entity is unknown, has no value, is too old or is not whole.

    Raises:
      RuntimeError: No running backend owns the domain of the entity.
    """
    text = self._state_text(entity_id, max_age, now)
    return None if text is None else parse_int(text)

  def get_bool(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> bool | None:
    """Return True for ``on``, ``true`` or ``1`` and False for ``off``, ``false`` or ``0``.

    Args:
      entity_id: Entity to read.
      max_age: Oldest accepted ``last_updated`` in seconds; no age check when None.
      now: Unix time the age is measured against; the current time when None.

    Returns:
      bool | None: The flag, or None when the entity is unknown, has no value, is too old or has another text.

    Raises:
      RuntimeError: No running backend owns the domain of the entity.
    """
    text = self._state_text(entity_id, max_age, now)
    return None if text is None else parse_bool(text)

  def get_time(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> datetime.datetime | None:
    """Return the state as a timezone-aware time; a state without offset is UTC.

    Args:
      entity_id: Entity to read.
      max_age: Oldest accepted ``last_updated`` in seconds; no age check when None.
      now: Unix time the age is measured against; the current time when None.

    Returns:
      datetime.datetime | None: The time, or None when the entity is unknown, has no value, is too old or is not a time.

    Raises:
      RuntimeError: No running backend owns the domain of the entity.
    """
    text = self._state_text(entity_id, max_age, now)
    return None if text is None else iso_to_datetime(text)

  def get_timestamp(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> float | None:
    """Return the state as Unix time: a plain number is taken as seconds, otherwise an ISO text is parsed.

    Args:
      entity_id: Entity to read.
      max_age: Oldest accepted ``last_updated`` in seconds; no age check when None.
      now: Unix time the age is measured against; the current time when None.

    Returns:
      float | None: The Unix time, or None when the entity is unknown, has no value, is too old or is not a time.

    Raises:
      RuntimeError: No running backend owns the domain of the entity.
    """
    text = self._state_text(entity_id, max_age, now)
    if text is None:
      return None
    number = parse_float(text)
    if number is not None:
      return number
    parsed = iso_to_datetime(text)
    return None if parsed is None else parsed.timestamp()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helpers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _state_text(self, entity_id: str, max_age: float | None, now: float | None) -> str | None:
    """Return the stripped state text of an entity that is known, has a value and is not too old.

    The record is read without a copy when the backend offers ``peek_state``.

    Args:
      entity_id: Entity to read.
      max_age: Oldest accepted ``last_updated`` in seconds; no age check when None.
      now: Unix time the age is measured against; the current time when None.

    Returns:
      str | None: The stripped state text, or None when the entity is unknown, empty or too old.
    """
    backend = self._backend(entity_id)
    state = getattr(backend, "peek_state", backend.get_state)(entity_id)
    if state is None:
      return None
    if max_age is not None:
      age = timestamp_age_sec(state.get("last_updated"), now)
      if age is None or age > max_age:
        return None
    text = str(state.get("state", "")).strip()
    return None if text.lower() in NO_VALUE else text

  def _entity_backends(self) -> list[Any]:
    """Return every started integration that declares entity domains."""
    return [value for value in self.backends.values() if getattr(value, "entity_domains", None) is not None]

  def _backend(self, entity_id: str) -> Any:
    """Return the started integration that owns the domain of an entity ID.

    Args:
      entity_id: Entity ID whose domain is looked up.

    Returns:
      Any: The backend that claims the domain, else the default backend.

    Raises:
      RuntimeError: No running backend claims the domain and none is the default.
    """
    return self._backend_for(entity_id.partition(".")[0], entity_id)

  def _backend_for(self, domain: str, entity_id: str | None = None) -> Any:
    """Return the started integration that owns a domain.

    Args:
      domain: Entity domain to look up.
      entity_id: Entity ID named in the error message, when there is one.

    Returns:
      Any: The backend that claims the domain, else the default backend.

    Raises:
      RuntimeError: No running backend claims the domain and none is the default.
    """
    default = None
    for backend in self._entity_backends():
      domains = backend.entity_domains
      if domains == DEFAULT_DOMAINS:
        default = backend
      elif domain in domains:
        return backend
    if default is None:
      raise RuntimeError(f"entities: no running backend owns the domain {domain!r}" + (f", needed for {entity_id}" if entity_id else ""))
    return default
