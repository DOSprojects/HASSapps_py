"""Price store: read and write the price document through any storage.

Public API:

  - ``Storage``: a protocol for something that keeps one JSON value, for example ``modules.persist.Persist``:

    - ``load(default=None)``: the stored value, ``default`` when there is none
    - ``save(value)``: store the value and return whether it succeeded
  - ``PriceStore(storage)``: reads and writes the document through a ``Storage``:

    - ``load()``: the stored document, or an empty one when nothing is stored
    - ``save(document)``: validate and store a document and return the stored form

Behavior:

  - Nothing is saved unless the whole document is valid; a stored document that is not valid raises ``PriceError`` when it is read.
  - Only the current schema is read; an older file is reported as invalid.
  - The module reads nothing from Home Assistant.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any, Protocol

# OWN MODULES
from .schema import PriceError, empty_document, normalize_prices, validate_prices


# =============================================================================
# CLASSES
# =============================================================================
class Storage(Protocol):
  """Keeps one JSON value, for example ``modules.persist.Persist``."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def load(self, default: Any = None) -> Any:
    """Return the stored value, ``default`` when there is none.

    Args:
      default: Value returned when nothing is stored.

    Returns:
      Any: The stored value, or ``default``.
    """
    ...

  def save(self, value: Any) -> bool:
    """Store the value and return whether it succeeded.

    Args:
      value: Value to store.

    Returns:
      bool: True when the value was stored.
    """
    ...


class PriceStore:
  """Read and write the price document through a ``Storage``; only valid documents are stored."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, storage: Storage) -> None:
    """Keep the storage; the file is created on the first save.

    Args:
      storage: Storage that keeps the document.
    """
    self._storage = storage

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def load(self) -> dict[str, Any]:
    """Return the stored document, or an empty one when nothing is stored.

    Returns:
      dict[str, Any]: The normalized price document.

    Raises:
      PriceError: The stored document is invalid.
    """
    stored = self._storage.load(None)
    if stored is None:
      return empty_document()
    problems = validate_prices(stored)
    if problems:
      raise PriceError(problems)
    return normalize_prices(stored)

  def save(self, document: Any) -> dict[str, Any]:
    """Validate and store a document and return the stored form.

    Args:
      document: The price document to validate and store.

    Returns:
      dict[str, Any]: The stored document.

    Raises:
      PriceError: The document is invalid; nothing is written.
      OSError: The storage could not write the document.
    """
    problems = validate_prices(document)
    if problems:
      raise PriceError(problems)
    stored = normalize_prices(document)
    if not self._storage.save(stored):
      raise OSError("price file not written")
    return stored
