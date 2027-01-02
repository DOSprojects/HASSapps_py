"""Engine settings: read the ``engine`` keys of the project configuration with their defaults in one place.

Public API:

  - ``EngineSettings(store)``: the numeric engine settings of one project:

    - ``supervisor(key, default)``: one number from ``engine.supervisor``
    - ``file_watch_interval(default)``: seconds between checks of the app files and runtime.yaml
    - ``max_queued_per_app()``: queued plus running callbacks allowed per app
    - ``slow_callback_ms()``: duration from which a callback is logged as slow

Settings:

  - ``engine.supervisor.<key>``: numbers for shutdown, health and restart; the keys are listed in the ``engine`` module docstring.
  - ``engine.file_watch_interval``: default is ``engine.supervisor.file_watch_interval``, then the given default.
  - ``engine.max_queued_per_app``: default 50; 0 or less means no limit.
  - ``engine.slow_callback_ms``: default 0; 0 or less turns the slow-callback warning off.

Behavior:

  - The values are read from the store on each call, so a change of the configuration applies to the next read.
  - A ``supervisor`` number that is negative, NaN or infinite raises ``ValueError``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import math

# OWN MODULES
from ..project_store import ProjectStore


# =============================================================================
# CLASSES
# =============================================================================
class EngineSettings:
  """Read the engine settings of a project.

  Attributes:
    store (ProjectStore): Project configuration that holds the ``engine`` section.
  """

  def __init__(self, store: ProjectStore) -> None:
    """Create the settings reader of one project.

    Args:
      store: Project configuration with the ``engine`` section.
    """
    self.store = store

  def supervisor(self, key: str, default: float) -> float:
    """Return one numeric setting of ``engine.supervisor``.

    Args:
      key: Setting name.
      default: Value used when the setting is absent.

    Returns:
      float: The configured value.

    Raises:
      ValueError: The value is not a finite number of at least 0.
    """
    supervisor = self.store.config.get("engine", {}).get("supervisor", {})
    value = float(supervisor.get(key, default))
    if not math.isfinite(value) or value < 0:
      raise ValueError(f"engine.supervisor.{key}: must be a finite number of at least 0, got {value}")
    return value

  def file_watch_interval(self, default: float) -> float:
    """Return the interval in seconds between checks of the source files.

    Args:
      default: Interval used when neither ``engine.file_watch_interval`` nor ``engine.supervisor.file_watch_interval`` is set.

    Returns:
      float: The configured interval; 0 disables the watching.
    """
    engine = self.store.config.get("engine", {})
    return float(engine.get("file_watch_interval", self.supervisor("file_watch_interval", default)))

  def max_queued_per_app(self) -> int:
    """Return the number of queued plus running callbacks allowed per app.

    Returns:
      int: The limit; 0 or less means no limit.
    """
    return int(self.store.config.get("engine", {}).get("max_queued_per_app", 50))

  def slow_callback_ms(self) -> float:
    """Return the duration in milliseconds from which a callback is logged as slow.

    Returns:
      float: The limit; 0 or less means no slow-callback warning.
    """
    return float(self.store.config.get("engine", {}).get("slow_callback_ms", 0))
