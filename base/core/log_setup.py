"""Logging: configure application, engine and integration logging.

Loggers write timestamped, source-labeled records to rotating UTF-8 files under the project log directory.

Public API:

  - ``build_app_logger``: create or replace the logger ``hassapps.<name>`` of an application, with a rotating file handler and optionally a console handler.
  - ``setup_main_logger``: configure the engine logger (``main.log``, also on the console), the runtime logger (``runtime.log``), the library loggers and the live levels.
  - ``integration_logger``: the logger of one integration, written to ``integrations/<name>.log``; created on first use.
  - ``read_log_levels``: the effective levels as a dict with ``engine``, ``runtime``, ``integrations``, ``integration_levels`` and ``libraries``.
  - ``apply_log_levels``: apply those levels to the loggers that exist now; loggers built later pick them up too.
  - ``close_integration_loggers``: close every integration logger and detach the library forwarders.
  - ``close_logger``: close and detach every handler of one logger.
  - ``parse_level``: convert a level name (case-insensitive: ``DEBUG``, ``INFO``, ``WARN``, ``WARNING``, ``ERROR``, ``CRITICAL``) or a number from code to its integer value.

Settings:

  - ``engine.logs`` in project.yaml:

    - ``log_dir``: directory of the log files (``log``, relative to the project root)
    - ``log_main``: file of the engine log (``log_file``, otherwise ``main.log``)
    - ``log_runtime``: file of the runtime log (``runtime.log``): callback problems, and every callback at DEBUG
    - ``log_size``: maximum file size, in bytes or as text ending in ``MB`` (1 MB)
        - ``log_generations``: number of rotated files kept (2)
    - ``external_libraries``: per third-party logger name a mapping with the optional ``integration``, the integration log that receives its records
  - ``log_levels`` in runtime.yaml holds all log levels: ``engine``, ``runtime`` (``INFO`` writes the callback problems, ``DEBUG`` every callback), ``integrations`` (one level,
    or a mapping with ``default`` and per integration a level) and ``libraries``. What it does not set is ``INFO``, and ``WARNING`` for a library.
  - Per application (``AppConfig``): ``log_file``, ``log_level``, ``log_size`` and ``log_generations`` override the defaults.

Behavior:

  - Each record reads ``date time LEVEL source: message``.
  - Logging never propagates to the root logger of an application or engine logger.
  - Filenames are resolved below the log directory; leading path separators are removed.
  - The levels of runtime.yaml win over the configured level for the engine, callbacks, health and integration loggers.
  - The removed project.yaml keys ``log_level``, ``log_integration_level``, ``log_runtime_level`` and ``external_libraries.<name>.level`` raise ``ValueError``, so none is ignored silently.
  - An unknown level name (levels in YAML must be names), a negative or malformed size, a malformed section and an unknown key in ``log_levels`` raise ``ValueError``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import logging as std_logging
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

# OWN MODULES
from .app import AppConfig
from .config_file import load_yaml
from .project_store import ProjectStore
from .utils import size_bytes

# =============================================================================
# GLOBALS
# =============================================================================
_LEVELS = {
  "DEBUG": std_logging.DEBUG,
  "INFO": std_logging.INFO,
  "WARN": std_logging.WARNING,
  "WARNING": std_logging.WARNING,
  "ERROR": std_logging.ERROR,
  "CRITICAL": std_logging.CRITICAL,
}
_lock = threading.RLock()
_LEVEL_SECTIONS = ("engine", "runtime", "integrations", "libraries")
_REMOVED_LOG_KEYS = ("log_level", "log_integration_level", "log_runtime_level")
_DEFAULT_LOG_SIZE = 1_048_576
_DEFAULT_LOG_GENERATIONS = 2
_integration_loggers: dict[str, tuple[str, std_logging.Logger]] = {}
_library_forward_handlers: dict[str, std_logging.Handler] = {}
_levels: dict[str, Any] = {}


# =============================================================================
# LOGGER CONFIGURATION
# =============================================================================
def build_app_logger(store: ProjectStore, config: AppConfig, name: str, *, console: bool = False) -> std_logging.Logger:
  """Create or replace an application logger with a rotating file handler.

  Args:
    store: Project paths and logging defaults.
    config: Per-application file, level, rotation size, and generation settings.
    name: Application name used in the logger name and default filename.
    console: Also write every record to the console.

  Returns:
    std_logging.Logger: Configured logger with one rotating UTF-8 file handler and optionally a console handler.
  """
  logs = store.logs
  default_size = size_bytes(logs.get("log_size", _DEFAULT_LOG_SIZE))
  default_generations = int(logs.get("log_generations", _DEFAULT_LOG_GENERATIONS))
  filename = config.log_file or f"{name.lower()}.log"
  path = _log_path(store, filename)
  path.parent.mkdir(parents=True, exist_ok=True)
  logger = std_logging.getLogger(f"hassapps.{name}")
  formatter = std_logging.Formatter("%(asctime)s %(levelname)-5s %(source)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
  with _lock:
    close_logger(logger)
    logger.setLevel(parse_level(_live_level(name) or config.log_level))
    logger.propagate = False
    handler = RotatingFileHandler(
      path,
      maxBytes=config.log_size if config.log_size is not None else default_size,
      backupCount=config.log_generations if config.log_generations is not None else default_generations,
      encoding="utf-8",
    )
    handler.addFilter(_SourceFilter(name))
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    if console:
      console_handler = std_logging.StreamHandler()
      console_handler.addFilter(_SourceFilter(name))
      console_handler.setFormatter(formatter)
      logger.addHandler(console_handler)
  return logger


def setup_main_logger(store: ProjectStore) -> std_logging.Logger:
  """Configure the rotating engine logger from project-wide logging settings.

  Args:
    store: Project paths and global logging settings.

  Returns:
    std_logging.Logger: Configured engine logger.
  """
  logs = store.logs
  apply_log_levels(read_log_levels(store))
  _configure_library_loggers(logs, store)
  build_app_logger(store, AppConfig(log_file=str(logs.get("log_runtime", "runtime.log"))), "engine.runtime")
  return build_app_logger(store, AppConfig(log_file=str(logs.get("log_main", logs.get("log_file", "main.log")))), "engine", console=True)


def integration_logger(store: ProjectStore, name: str) -> std_logging.Logger:
  """Return the logger of one integration, writing ``integrations/<name>.log`` under the project log directory.

  Args:
    store: Project paths and logging defaults.
    name: Integration name, for example ``mqtt``.

  Returns:
    std_logging.Logger: Logger with its own rotating file handler, created on first use.
  """
  log_dir = str(store.log_dir)
  with _lock:
    entry = _integration_loggers.get(name)
    if entry is not None and entry[0] == log_dir and entry[1].handlers:
      return entry[1]
    logger = build_app_logger(store, AppConfig(log_file=f"integrations/{name}.log"), f"integration.{name}")
    _integration_loggers[name] = (log_dir, logger)
    return logger


def parse_level(level: str | int) -> int:
  """Convert a numeric or named logging level to its integer value.

  Args:
    level: Numeric level (from code) or case-insensitive level name; levels from YAML are always names.

  Returns:
    int: Numeric level accepted by the logging package.

  Raises:
    ValueError: The level name is not supported; a number as text, such as ``"10"``, is not a name.
  """
  if isinstance(level, int):
    return level
  try:
    return _LEVELS[str(level).upper()]
  except KeyError as error:
    raise ValueError(f"Unknown log level '{level}'; use one of {', '.join(_LEVELS)}") from error


def read_log_levels(store: ProjectStore, section: Any = None) -> dict[str, Any]:
  """Read the effective log levels from the ``log_levels`` section of runtime.yaml; what it does not set is ``INFO`` (``WARNING`` for libraries).

  Args:
    store: Project configuration and paths.
    section: The ``log_levels`` section when the caller has read runtime.yaml already; ``None`` reads the file.

  Returns:
    dict[str, Any]: ``engine`` (engine and health logs), ``integrations`` (default level of the integration logs), ``integration_levels``
      (integration name to level), ``runtime`` (the runtime log of the callbacks) and ``libraries`` (name to level).

  Raises:
    ValueError: A level is unknown, a section is not a mapping, ``log_levels`` has an unknown key, an ``external_libraries`` entry is not a mapping or
      a level key of the removed project.yaml settings is present.
  """
  logs = store.logs
  removed = [key for key in _REMOVED_LOG_KEYS if key in logs]
  libraries = logs.get("external_libraries") or {}
  if not isinstance(libraries, dict) or not all(isinstance(item, dict) for item in libraries.values()):
    raise ValueError("engine.logs.external_libraries must map each library name to a mapping with 'integration'")
  removed += [f"external_libraries.{name}.level" for name, item in libraries.items() if "level" in item]
  if removed:
    raise ValueError(f"engine.logs keys removed, set the levels in the log_levels section of runtime.yaml instead: {', '.join(removed)}")
  levels: dict[str, Any] = {
    "engine": "INFO",
    "integrations": "INFO",
    "integration_levels": {},
    "runtime": "INFO",
    "libraries": dict.fromkeys(libraries, "WARNING"),
  }
  if section is None and store.runtime_path.is_file():
    section = load_yaml(store.runtime_path).get("log_levels")
  if section:
    if not isinstance(section, dict):
      raise ValueError("log_levels must be a mapping with engine, runtime, integrations and libraries")
    unknown = sorted(str(key) for key in section if key not in _LEVEL_SECTIONS)
    if unknown:
      raise ValueError(f"Unknown key in log_levels: {', '.join(unknown)}; use {', '.join(_LEVEL_SECTIONS)}")
    if "engine" in section:
      levels["engine"] = str(section["engine"])
    if "runtime" in section:
      levels["runtime"] = str(section["runtime"])
    integrations = section.get("integrations")
    if isinstance(integrations, dict):
      levels["integrations"] = str(integrations.get("default", levels["integrations"]))
      levels["integration_levels"] = {str(name): str(level) for name, level in integrations.items() if name != "default"}
    elif integrations is not None:
      levels["integrations"] = str(integrations)
    overrides = section.get("libraries") or {}
    if not isinstance(overrides, dict):
      raise ValueError("log_levels.libraries must map library names to levels")
    levels["libraries"].update({str(name): str(level) for name, level in overrides.items()})
  for level in (levels["engine"], levels["runtime"], levels["integrations"], *levels["integration_levels"].values(), *levels["libraries"].values()):
    parse_level(level)
  return levels


def apply_log_levels(levels: dict[str, Any]) -> None:
  """Apply log levels to the loggers that exist now; loggers built later pick them up too.

  Args:
    levels: Levels returned by ``read_log_levels``.
  """
  with _lock:
    removed = set(_levels.get("libraries", {})) - set(levels["libraries"])
    _levels.clear()
    _levels.update(levels)
    for name in removed:
      std_logging.getLogger(name).setLevel(std_logging.WARNING)
    for name in ("engine", "health", "engine.runtime", *(f"integration.{key}" for key in _integration_loggers)):
      std_logging.getLogger(f"hassapps.{name}").setLevel(parse_level(_live_level(name) or "INFO"))
    for name, level in levels["libraries"].items():
      std_logging.getLogger(name).setLevel(parse_level(level))


def close_integration_loggers() -> None:
  """Close every integration logger and detach the third-party library forwarders."""
  with _lock:
    for name, forward_handler in tuple(_library_forward_handlers.items()):
      std_logging.getLogger(name).removeHandler(forward_handler)
      forward_handler.close()
    _library_forward_handlers.clear()
    for _, logger in _integration_loggers.values():
      close_logger(logger)
    _integration_loggers.clear()


def close_logger(logger: std_logging.Logger | None) -> None:
  """Close and detach every handler currently attached to a logger.

  Args:
    logger: Logger whose handlers should be closed; ``None`` is ignored.
  """
  if logger is None:
    return
  for handler in tuple(logger.handlers):
    logger.removeHandler(handler)
    handler.close()


# =============================================================================
# PRIVATE HELPERS
# =============================================================================
class _SourceFilter(std_logging.Filter):
  """Add the application source name to every log record passing through a handler.

  Attributes:
    source (str): Source label written into each record.
  """

  def __init__(self, source: str) -> None:
    """Create a filter that labels records with one source.

    Args:
      source: Source label written into each record.
    """
    super().__init__()
    self.source = source

  def filter(self, record: std_logging.LogRecord) -> bool:
    """Attach the configured source label to a log record.

    Args:
      record: Record being prepared for formatting.

    Returns:
      bool: Always ``True`` so the record is retained.
    """
    record.source = self.source
    return True


def _live_level(name: str) -> str | None:
  """Return the live level of a logger from the levels of runtime.yaml and project.yaml.

  Args:
    name: Logger name without the ``hassapps.`` prefix.

  Returns:
    str | None: The level for the engine, health, runtime and integration loggers; None for other loggers or before the levels are applied.
  """
  if not _levels:
    return None
  if name in ("engine", "health"):
    return _levels["engine"]
  if name == "engine.runtime":
    return _levels["runtime"]
  if name.startswith("integration."):
    return _levels["integration_levels"].get(name.removeprefix("integration."), _levels["integrations"])
  return None


def _log_path(store: ProjectStore, filename: str) -> Path:
  """Resolve a configured log filename below the project log directory.

  Args:
    store: Store providing the absolute log directory.
    filename: Log filename; leading path separators are removed.

  Returns:
    Path: Absolute path for the log file.
  """
  return store.log_dir / filename.lstrip("/\\")


def _configure_library_loggers(logs: dict[str, Any], store: ProjectStore) -> None:
  """Apply ``engine.logs.external_libraries`` to the third-party loggers.

  Each library gets its level from the live levels (default WARNING) and, optionally, an ``integration`` log that receives its records.

  Args:
    logs: The ``engine.logs`` settings, already checked by ``read_log_levels``.
    store: Project paths and logging defaults.
  """
  libraries = logs.get("external_libraries") or {}
  with _lock:
    for name, setting in libraries.items():
      logger = std_logging.getLogger(name)
      logger.setLevel(parse_level(_levels.get("libraries", {}).get(name, "WARNING")))
      old_handler = _library_forward_handlers.pop(name, None)
      if old_handler is not None:
        logger.removeHandler(old_handler)
        old_handler.close()
      if setting.get("integration"):
        logger.propagate = False
        forward_handler = _ForwardHandler(store, str(setting["integration"]))
        logger.addHandler(forward_handler)
        _library_forward_handlers[name] = forward_handler


class _ForwardHandler(std_logging.Handler):
  """Forward third-party records to the log of one integration.

  Attributes:
    store (ProjectStore): Project paths and logging defaults.
    integration (str): Name of the integration whose log receives the records.
  """

  def __init__(self, store: ProjectStore, integration: str) -> None:
    """Create a handler that routes records to one integration log.

    Args:
      store: Project paths and logging defaults.
      integration: Name of the integration whose log receives the records.
    """
    super().__init__()
    self.store = store
    self.integration = integration

  def emit(self, record: std_logging.LogRecord) -> None:
    """Forward one record to the logger of the integration.

    Args:
      record: Log record to forward.
    """
    try:
      integration_logger(self.store, self.integration).handle(record)
    except Exception:
      self.handleError(record)
