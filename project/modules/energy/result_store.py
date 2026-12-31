"""Result store: the latest result of every rule, shared by the rules of one controller.

Public API:

  - ``Result``: one stored result.
  - ``ResultStore``: keeps the latest result per rule name:

    - ``put(name, value, tick, at, ttl)``: replace the result of a rule
    - ``get(name)``: the latest result of a rule, or None when it has not produced one
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# OWN MODULES

# =============================================================================
# RESULT CLASS
# =============================================================================
@dataclass(frozen=True)
class Result:
  """One stored result.

  Attributes:
    value: Plain dict whose structure the producer owns.
    tick: Counter of the tick in which it was produced.
    at: Timestamp of that tick.
    ttl: Age in ticks above which a reader counts the result as missing.
  """

  value: dict[str, Any]
  tick: int
  at: float
  ttl: int

# =============================================================================
# RESULT STORE CLASS
# =============================================================================
class ResultStore:
  """Keep the latest result per rule name."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self) -> None:
    """Create an empty store."""
    self._results: dict[str, Result] = {}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def put(self, name: str, value: dict[str, Any], tick: int, at: float, ttl: int) -> None:
    """Replace the result of a rule.

    Args:
      name: Name of the rule result.
      value: The result.
      tick: Counter of the tick.
      at: Timestamp of the tick.
      ttl: Age in ticks above which the result counts as missing.
    """
    self._results[name] = Result(value, tick, at, ttl)

  def get(self, name: str) -> Result | None:
    """Return the latest result of a rule, or None when it has not produced one.

    Args:
      name: Name of the rule result.

    Returns:
      Result | None: The latest result, or None when the rule has not produced one.
    """
    return self._results.get(name)
