"""Mem startup: register the in-memory state store.

Validates the optional YAML settings and registers the in-memory state store with the engine.

Public API:

  - ``start_from_config(engine, store)``: create and register the store; ``integrations.mem`` is optional.

Settings:

  - ``max_tags``: the most tags held (default 200).
  - ``max_bytes``: the largest value, measured as JSON text (default 1000000).
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

# OWN MODULES
from core.engine import Engine
from core.project_store import ProjectStore

from .mem import Mem


# =============================================================================
# STARTUP
# =============================================================================
def start_from_config(engine: Engine, store: ProjectStore) -> Mem:
  """Create and register the store; ``integrations.mem`` is optional.

  Args:
    engine: Runtime engine that owns integrations and events.
    store: Resolved project configuration; the optional ``integrations.mem`` mapping may hold ``max_tags`` and ``max_bytes``.

  Returns:
    Mem: The registered store.

  Raises:
    ValueError: The configuration is not a mapping, has unknown keys or a limit is invalid.
    RuntimeError: The integration is already started.
  """
  config = store.config.get("integrations", {}).get("mem") or {}
  if not isinstance(config, dict):
    raise ValueError("[integrations.mem] must be a mapping")
  unknown = set(config) - {"max_tags", "max_bytes"}
  if unknown:
    raise ValueError(f"[integrations.mem]: unknown keys {sorted(unknown)}")
  if "mem" in engine.integrations:
    raise RuntimeError("mem integration already started")
  client = Mem(engine, max_tags=int(config.get("max_tags", 200)), max_bytes=int(config.get("max_bytes", 1_000_000)))
  engine.integrations["mem"] = client
  return client
