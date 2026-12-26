"""Persist: small JSON state file with atomic writes.

Public API:

  - ``Persist(path, max_bytes=DEFAULT_MAX_BYTES, logger=None)``: one JSON-compatible value in a file:

    - ``load(default=None)``: the stored value, or ``default`` when the file is missing, too large or not valid JSON
    - ``save(value)``: write the value atomically; return whether it was written
  - ``DEFAULT_MAX_BYTES``: the default size limit, 1000000 bytes.

Behavior:

  - ``load`` never raises for a missing, oversized or corrupt file; it logs a warning and returns the default.
  - ``save`` writes a temporary file in the same directory and replaces the target, so a crash never leaves a partial file.
  - ``save`` returns False when the value is not serializable, too large or the write failed; the previous file stays intact.
  - Both calls block on disk I/O: run them from a synchronous callback or ``asyncio.to_thread``, never on the event loop.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

# =============================================================================
# GLOBALS
# =============================================================================

DEFAULT_MAX_BYTES = 1_000_000


# =============================================================================
# CLASSES
# =============================================================================
class Persist:
  """Persist one JSON-compatible value in a file.

  ``load`` never raises for a missing, oversized or corrupt file; it logs and returns the default. ``save`` writes a temporary file in the
  same directory and replaces the target, so a crash never leaves a partial file. Both calls block on disk I/O: run them from a
  synchronous callback or ``asyncio.to_thread``, never on the event loop.

  Attributes:
    path: File that holds the value.
    max_bytes: Largest file ``load`` accepts and ``save`` writes."""

  def __init__(self, path: str | Path, max_bytes: int = DEFAULT_MAX_BYTES, logger: logging.Logger | None = None) -> None:
    """Store the path and the size limit.

    Args:
      path (str | Path): File that holds the value.
      max_bytes (int): Largest accepted file size in bytes.
      logger (logging.Logger | None): Logger for warnings; the module logger when omitted."""
    self.path = Path(path)
    self.max_bytes = max_bytes
    self.logger = logger or logging.getLogger(__name__)

  def load(self, default: Any = None) -> Any:
    """Read the stored value.

    Args:
      default (Any): Returned when the file is missing, too large or not valid JSON.

    Returns:
      Any: The stored value, or ``default``."""
    try:
      if self.path.stat().st_size > self.max_bytes:
        self.logger.warning("State file too large, ignored; path=%s limit=%d", self.path, self.max_bytes)
        return default
      return json.loads(self.path.read_text(encoding="utf-8"))
    except FileNotFoundError:
      return default
    except (OSError, ValueError) as error:
      self.logger.warning("State file unreadable, ignored; path=%s reason=%r", self.path, error)
      return default

  def save(self, value: Any) -> bool:
    """Write the value atomically.

    Args:
      value (Any): JSON-compatible value.

    Returns:
      bool: True when written; False when the value is not serializable, too large, or the write failed. The previous file stays intact."""
    temp_name: str | None = None
    try:
      text = json.dumps(value, separators=(",", ":"), allow_nan=False)
      if len(text.encode("utf-8")) > self.max_bytes:
        self.logger.warning("State too large, not saved; path=%s limit=%d", self.path, self.max_bytes)
        return False
      self.path.parent.mkdir(parents=True, exist_ok=True)
      with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, prefix=self.path.name, suffix=".tmp", delete=False) as handle:
        temp_name = handle.name
        handle.write(text)
      os.replace(temp_name, self.path)
      return True
    except (OSError, TypeError, ValueError) as error:
      self.logger.warning("State not saved; path=%s reason=%r", self.path, error)
      if temp_name is not None:
        Path(temp_name).unlink(missing_ok=True)
      return False
