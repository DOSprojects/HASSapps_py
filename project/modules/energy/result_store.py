"""Result store: the latest result of every rule, shared by the rules of one controller.

Public API:

  - ``Result``: one stored result.
  - ``ResultStore``: keeps the latest result per rule name:

    - ``put(name, value, tick, at, ttl)``: replace the result of a rule
    - ``get(name)``: the latest result of a rule, or None when it has not produced one
    - ``add_reporter(name, reporter)``: register the function that reports the data of a rule
    - ``report(name, level)``: the report of a rule at ``info`` or ``debug`` level, or None when it has none
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from collections.abc import Callable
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
    self._reporters: dict[str, Callable[[str], dict[str, Any] | None]] = {}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def add_reporter(self, name: str, reporter: Callable[[str], dict[str, Any] | None]) -> None:
    """Register the function that reports the data of a rule.

    Args:
      name: Name of the rule result.
      reporter: Function that takes the level (``info`` or ``debug``) and returns the report.
    """
    self._reporters[name] = reporter

  def report(self, name: str, level: str) -> dict[str, Any] | None:
    """Return the report of a rule.

    Args:
      name: Name of the rule result.
      level: ``info`` or ``debug``.

    Returns:
      dict[str, Any] | None: The report; the plain result when the rule has no reporter; None without a result.
    """
    reporter = self._reporters.get(name)
    if reporter is not None:
      return reporter(level)
    result = self._results.get(name)
    return None if result is None else result.value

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
