"""Runtime: the state that the engine services share.

Public API:

  - ``AppEntry``: registration and runtime state of one application (type, config, instance, context, stats, source file).
  - ``Runtime(store)``: the shared state of one engine:

    - ``app_level(entry)``: the log level of an app

Behavior:

  - The engine, the dispatcher, the event bus and the supervisors depend on this object and not on each other's internals.
    The ``Engine`` exposes the same dictionaries under the names ``apps``, ``failed_apps`` and ``integrations``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# OWN MODULES
from ..app import App, AppConfig, AppContext
from ..health import AppStats, LinkRegistry
from ..project_store import ProjectStore
from .settings import EngineSettings


# =============================================================================
# CLASSES
# =============================================================================
@dataclass
class AppEntry:
  """Registration and mutable runtime state for one application.

  Attributes:
    app_type (type[App]): Application class used to create instances.
    config (AppConfig): Configuration currently applied to the application.
    app (App | None): Running application instance, or None when stopped.
    context (AppContext | None): Runtime context of the current instance.
    stats (AppStats): Lifecycle and callback health counters.
    file (Path | None): Source file used for reload watching, when file-loaded.
  """

  app_type: type[App]
  config: AppConfig
  app: App | None = None
  context: AppContext | None = None
  stats: AppStats = field(default_factory=AppStats)
  file: Path | None = None


class Runtime:
  """Hold the state that the engine services share.

  Attributes:
    store (ProjectStore): Project configuration and paths.
    settings (EngineSettings): Reader of the ``engine`` settings.
    apps (dict[str, AppEntry]): Registered applications by name.
    failed_apps (dict[str, str]): Error text by app file that failed to load.
    integrations (dict[str, Any]): Started integrations by name.
    links (LinkRegistry): Health registry of the external links.
    app_levels (dict[Path, str]): Log level by resolved app file, from runtime.yaml.
    running (bool): True while the engine event loop is processing events.
    stopping (bool): True once shutdown has begun; background loops exit and new work is refused.
    logger (logging.Logger): Engine logger, ``hassapps.engine``.
    run_logger (logging.Logger): Runtime log of the callbacks, ``hassapps.engine.runtime``; it has its own level.
  """

  def __init__(self, store: ProjectStore) -> None:
    """Create the empty state of one engine.

    Args:
      store: Project configuration and paths.
    """
    self.store = store
    self.settings = EngineSettings(store)
    self.apps: dict[str, AppEntry] = {}
    self.failed_apps: dict[str, str] = {}
    self.integrations: dict[str, Any] = {}
    self.links = LinkRegistry()
    self.app_levels: dict[Path, str] = {}
    self.running = False
    self.stopping = False
    self.logger = logging.getLogger("hassapps.engine")
    self.run_logger = logging.getLogger("hassapps.engine.runtime")

  def app_level(self, entry: AppEntry) -> str:
    """Return the log level of an app.

    Args:
      entry: Registration of the app.

    Returns:
      str: The level listed in runtime.yaml for its file, else the level of its ``AppConfig``.
    """
    if entry.file is not None:
      return self.app_levels.get(entry.file.resolve(), entry.config.log_level)
    return entry.config.log_level
