"""
Typed readers of cached Home Assistant entity states.

``StateReaders`` adds ``get_string``, ``get_float``, ``get_int``, ``get_bool``, ``get_timestamp`` and ``get_time`` to any class that has a
``get_state`` method. Each reader returns None when the entity is unknown, its state is ``unavailable`` or ``unknown``, the state is older than the
optional ``max_age`` or it cannot be converted.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import datetime
import math
import time
from typing import Any

# =============================================================================
# GLOBALS
# =============================================================================
NO_VALUE = ("", "unavailable", "unknown")
TRUE_TEXT = ("on", "true")
FALSE_TEXT = ("off", "false")


# =============================================================================
# CONVERSION
# =============================================================================
def parse_time(raw: Any) -> datetime.datetime | None:
  """Return the timezone-aware time of an ISO text, or None when it is not one; a time without offset is UTC."""
  try:
    parsed = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
  except ValueError:
    return None
  return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)


def parse_float(text: str) -> float | None:
  """Return the finite number in a text, or None."""
  try:
    value = float(text)
  except ValueError:
    return None
  return value if math.isfinite(value) else None


def entity_age(state: dict[str, Any], now: float | None = None) -> float | None:
  """Return the age in seconds of an entity update, or None when ``last_updated`` is absent or invalid.

  Args:
    state: Entity state containing an ISO ``last_updated`` value.
    now: Unix time to measure against; the current time when None."""
  updated = parse_time(state.get("last_updated")) if state.get("last_updated") else None
  if updated is None:
    return None
  return max(0.0, (time.time() if now is None else now) - updated.timestamp())


# =============================================================================
# READERS
# =============================================================================
class StateReaders:
  """Typed readers on top of ``get_state``; the class that mixes them in provides ``get_state``."""

  def get_state(self, entity_id: str) -> dict[str, Any] | None:
    """Return the state of an entity, or None when it is unknown."""
    raise NotImplementedError

  def _text(self, entity_id: str, max_age: float | None, now: float | None) -> str | None:
    """Return the stripped state text of an entity that is known, has a value and is not too old."""
    state = self.get_state(entity_id)
    if state is None:
      return None
    if max_age is not None:
      age = entity_age(state, now)
      if age is None or age > max_age:
        return None
    text = str(state.get("state", "")).strip()
    return None if text.lower() in NO_VALUE else text

  def get_string(self, entity_id: str, *, lower: bool = False, max_age: float | None = None, now: float | None = None) -> str | None:
    """Return the state text, stripped and optionally lower case.

    Args:
      entity_id: Entity to read.
      lower: Return the text in lower case.
      max_age: Oldest accepted ``last_updated`` in seconds; no age check when None.
      now: Unix time the age is measured against; the current time when None."""
    text = self._text(entity_id, max_age, now)
    return text.lower() if lower and text is not None else text

  def get_float(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> float | None:
    """Return the state as a finite number. Arguments as in ``get_string``."""
    text = self._text(entity_id, max_age, now)
    return None if text is None else parse_float(text)

  def get_int(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> int | None:
    """Return the state as a whole number: ``3`` and ``3.0`` give 3, ``3.5`` gives None. Arguments as in ``get_string``."""
    value = self.get_float(entity_id, max_age=max_age, now=now)
    return int(value) if value is not None and value.is_integer() else None

  def get_bool(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> bool | None:
    """Return True for ``on`` or ``true`` and False for ``off`` or ``false``, otherwise None. Arguments as in ``get_string``."""
    text = self._text(entity_id, max_age, now)
    if text is None:
      return None
    text = text.lower()
    return True if text in TRUE_TEXT else False if text in FALSE_TEXT else None

  def get_time(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> datetime.datetime | None:
    """Return the state as a timezone-aware time; a state without offset is UTC. Arguments as in ``get_string``."""
    text = self._text(entity_id, max_age, now)
    return None if text is None else parse_time(text)

  def get_timestamp(self, entity_id: str, *, max_age: float | None = None, now: float | None = None) -> float | None:
    """Return the state as Unix time: a plain number is taken as seconds, otherwise an ISO text is parsed. Arguments as in ``get_string``."""
    text = self._text(entity_id, max_age, now)
    if text is None:
      return None
    number = parse_float(text)
    if number is not None:
      return number
    parsed = parse_time(text)
    return None if parsed is None else parsed.timestamp()
