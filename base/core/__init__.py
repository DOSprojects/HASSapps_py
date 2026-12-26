"""Python runtime core of HASSapps.

Re-exports the public API so that apps and integrations import from here (``from core import App, TrigEvery``) instead of from the submodules.

Public API:

  - App model: ``App``, ``AppConfig``, ``AppContext``, ``TriggerHandle``, ``add_handle``, ``delete_handle``, ``delete_all_handles``.
  - Engine: ``Engine``, ``EngineEvent``.
  - Health: ``AppLockTimeout``, ``AppStats``, ``LinkRegistry``, ``LinkState``, ``StopType``.
  - Loading: ``load_yaml``, ``load_app_files``, ``load_configured_apps``, ``start_configured_integrations``.
  - Logging: ``build_app_logger``, ``close_integration_loggers``, ``close_logger``, ``integration_logger``, ``setup_main_logger``.
  - Project store: ``ProjectStore``, ``SecretError``, ``resolve_secrets``.
  - Triggers: ``TrigAfter``, ``TrigAt``, ``TrigDaily``, ``TrigEvent``, ``TrigEvery``, ``TrigState``, ``TrigTask``, ``cancellable_sleep``, ``iscancelled``.
  - ``__version__``: version of the runtime.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# OWN MODULES
from .app import App, AppConfig, AppContext, TriggerHandle, add_handle, delete_all_handles, delete_handle
from .config_file import load_yaml
from .engine import Engine, EngineEvent
from .health import AppLockTimeout, AppStats, LinkRegistry, LinkState, StopType
from .loader import load_app_files, load_configured_apps, start_configured_integrations
from .logging import build_app_logger, close_integration_loggers, close_logger, integration_logger, setup_main_logger
from .project_store import ProjectStore, SecretError, resolve_secrets
from .triggers import TrigAfter, TrigAt, TrigDaily, TrigEvent, TrigEvery, TrigState, TrigTask, cancellable_sleep, iscancelled

# =============================================================================
# GLOBALS
# =============================================================================
__version__ = "0.1.0"

__all__ = [
  # App model
  "App",
  "AppConfig",
  "AppContext",
  "TriggerHandle",
  "add_handle",
  "delete_all_handles",
  "delete_handle",
  # Engine
  "Engine",
  "EngineEvent",
  # Health
  "AppLockTimeout",
  "AppStats",
  "LinkRegistry",
  "LinkState",
  "StopType",
  # Loading
  "load_yaml",
  "load_app_files",
  "load_configured_apps",
  "start_configured_integrations",
  # Logging
  "build_app_logger",
  "close_integration_loggers",
  "close_logger",
  "integration_logger",
  "setup_main_logger",
  # Project store
  "ProjectStore",
  "SecretError",
  "resolve_secrets",
  # Triggers
  "TrigAfter",
  "TrigAt",
  "TrigDaily",
  "TrigEvent",
  "TrigEvery",
  "TrigState",
  "TrigTask",
  "cancellable_sleep",
  "iscancelled",
  "__version__",
]
