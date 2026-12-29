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
  - ``parse_level``: convert a level name (case-insensitive: ``DEBUG``, ``INFO``, ``WARN``, ``WARNING``, ``ERROR``, ``CRITICAL``) or number to its integer value.

Settings:

  - ``engine.logs`` in project.yaml:

    - ``log_dir``: directory of the log files (``log``, relative to the project root)
    - ``log_main``: file of the engine log (``log_file``, otherwise ``main.log``)
    - ``log_level``: level of the engine and the default of the others (``INFO``)
    - ``log_integration_level``: default level of the integration logs (``log_level``)
    - ``log_runtime_level``: level of the runtime log: ``INFO`` writes the callback problems, ``DEBUG`` every callback (``INFO``)
    - ``log_runtime``: file of the runtime log (``runtime.log``): callback problems, and every callback at DEBUG
    - ``log_size``: maximum file size, in bytes or as text ending in ``MB`` (1 MB)
    - ``log_generations``: number of rotated files kept (1)
    - ``external_libraries``: per third-party logger name a mapping with ``level`` (``WARNING``) and optionally ``integration``, the integration log that receives its records
  - ``log_levels`` in runtime.yaml: ``engine``, ``runtime``, ``integrations`` (one level, or a mapping with ``default`` and per integration a level) and ``libraries``; they override project.yaml.
  - Per application (``AppConfig``): ``log_file``, ``log_level``, ``log_size`` and ``log_generations`` override the defaults.

Behavior:

  - Each record reads ``date time LEVEL source: message``.
  - Logging never propagates to the root logger of an application or engine logger.
  - Filenames are resolved below the log directory; leading path separators are removed.
  - The levels of runtime.yaml win over the configured level for the engine, callbacks, health and integration loggers.
  - An unknown level, a negative or malformed size and a malformed section raise ``ValueError``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import logging as std_logging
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
_integration_loggers: dict[str, tuple[str, std_logging.Logger]] = {}
_library_forward_handlers: dict[str, std_logging.Handler] = {}
_levels: dict[str, Any] = {}


# =============================================================================
# LOGGER CONFIGURATION
# =============================================================================
def build_app_logger(store: ProjectStore, config: AppConfig, name: str, *, console: bool = False) -> std_logging.Logger:
  """Create or replace an application logger with a rotating file handler.

  Args:
    store (ProjectStore): Project paths and logging defaults.
    config (AppConfig): Per-application file, level, rotation size, and generation settings.
    name (str): Application name used in the logger name and default filename.
    console (bool): Also write every record to the console.

  Returns:
    std_logging.Logger: Configured logger with one rotating UTF-8 file handler and optionally a console handler.
  """
  logs = store.logs
  default_size = size_bytes(logs.get("log_size", 1_048_576))
  default_generations = int(logs.get("log_generations", 1))
  filename = config.log_file or f"{name.lower()}.log"
  path = _log_path(store, filename)
  path.parent.mkdir(parents=True, exist_ok=True)
  logger = std_logging.getLogger(f"hassapps.{name}")
  close_logger(logger)
  logger.setLevel(parse_level(_configured_level(name, config.log_level)))
  logger.propagate = False
  handler = RotatingFileHandler(
    path,
    maxBytes=config.log_size if config.log_size is not None else default_size,
    backupCount=config.log_generations if config.log_generations is not None else default_generations,
    encoding="utf-8",
  )
  handler.addFilter(_SourceFilter(name))
  formatter = std_logging.Formatter("%(asctime)s %(levelname)-5s %(source)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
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
    store (ProjectStore): Project paths and global logging settings.

  Returns:
    std_logging.Logger: Configured engine logger.
  """
  logs = store.logs
  config = AppConfig(
    log_file=str(logs.get("log_main", logs.get("log_file", "main.log"))),
    log_level=str(logs.get("log_level", "INFO")),
    log_size=size_bytes(logs.get("log_size", 1_048_576)),
    log_generations=int(logs.get("log_generations", 1)),
  )
  apply_log_levels(read_log_levels(store))
  _configure_library_loggers(logs, store)
  build_app_logger(store, AppConfig(log_file=str(logs.get("log_runtime", "runtime.log")), log_level="INFO", log_size=config.log_size, log_generations=config.log_generations), "engine.runtime")
  return build_app_logger(store, config, "engine", console=True)


def integration_logger(store: ProjectStore, name: str) -> std_logging.Logger:
  """Return the logger of one integration, writing ``integrations/<name>.log`` under the project log directory.

  Args:
    store (ProjectStore): Project paths and logging defaults.
    name (str): Integration name, for example ``mqtt``.

  Returns:
    std_logging.Logger: Logger with its own rotating file handler, created on first use.
  """
  log_dir = str(store.log_dir)
  entry = _integration_loggers.get(name)
  if entry is not None and entry[0] == log_dir and entry[1].handlers:
    return entry[1]
  logs = store.logs
  level = str(logs.get("log_integration_level", logs.get("log_level", "INFO")))
  logger = build_app_logger(store, AppConfig(log_file=f"integrations/{name}.log", log_level=level), f"integration.{name}")
  _integration_loggers[name] = (log_dir, logger)
  return logger


def parse_level(level: str | int) -> int:
  """Convert a numeric or named logging level to its integer value.

  Args:
    level (str | int): Numeric level or case-insensitive supported level name.

  Returns:
    int: Numeric level accepted by the logging package.

  Raises:
    ValueError: The level name is not supported.
  """
  if isinstance(level, int):
    return level
  try:
    return _LEVELS[str(level).upper()]
  except KeyError as error:
    raise ValueError(f"Unknown log level '{level}'") from error


def read_log_levels(store: ProjectStore, section: Any = None) -> dict[str, Any]:
  """Read the effective log levels: the ``engine.logs`` settings of project.yaml, overridden by the ``log_levels`` section of runtime.yaml.

  Args:
    store (ProjectStore): Project configuration and paths.
    section (Any): The ``log_levels`` section when the caller has read runtime.yaml already; ``None`` reads the file.

  Returns:
    dict[str, Any]: ``engine`` (engine and health logs), ``integrations`` (default level of the integration logs), ``integration_levels``
      (integration name to level), ``runtime`` (the runtime log of the callbacks) and ``libraries`` (name to level).

  Raises:
    ValueError: A level is unknown or a section is not a mapping.
  """
  logs = store.logs
  base = str(logs.get("log_level", "INFO"))
  libraries = logs.get("external_libraries") or {}
  levels: dict[str, Any] = {
    "engine": base,
    "integrations": str(logs.get("log_integration_level", base)),
    "integration_levels": {},
    "runtime": str(logs.get("log_runtime_level", "INFO")),
    "libraries": {name: str(item.get("level", "WARNING")) for name, item in libraries.items() if isinstance(item, dict)},
  }
  if section is None and store.runtime_path.is_file():
    section = load_yaml(store.runtime_path).get("log_levels")
  if section:
    if not isinstance(section, dict):
      raise ValueError("log_levels must be a mapping with engine, integrations and libraries")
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
    levels (dict[str, Any]): Levels returned by ``read_log_levels``.
  """
  removed = set(_levels.get("libraries", {})) - set(levels["libraries"])
  _levels.clear()
  _levels.update(levels)
  for name in removed:
    std_logging.getLogger(name).setLevel(std_logging.WARNING)
  for name in ("engine", "health"):
    std_logging.getLogger(f"hassapps.{name}").setLevel(parse_level(levels["engine"]))
  std_logging.getLogger("hassapps.engine.runtime").setLevel(parse_level(levels["runtime"]))
  for name, (_, logger) in _integration_loggers.items():
    logger.setLevel(parse_level(levels["integration_levels"].get(name, levels["integrations"])))
  for name, level in levels["libraries"].items():
    std_logging.getLogger(name).setLevel(parse_level(level))


def close_integration_loggers() -> None:
  """Close every integration logger and detach the third-party library forwarders."""
  for name, forward_handler in tuple(_library_forward_handlers.items()):
    std_logging.getLogger(name).removeHandler(forward_handler)
    forward_handler.close()
  _library_forward_handlers.clear()
  for _, logger in _integration_loggers.values():
    close_logger(logger)
  _integration_loggers.clear()
  close_logger(std_logging.getLogger("hassapps.engine.runtime"))


def close_logger(logger: std_logging.Logger | None) -> None:
  """Close and detach every handler currently attached to a logger.

  Args:
    logger (std_logging.Logger | None): Logger whose handlers should be closed; ``None`` is ignored.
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
    source (str): Source label written into each record."""

  def __init__(self, source: str) -> None:
    """Create a filter that labels records with one source.

    Args:
      source (str): Source label written into each record.
    """
    super().__init__()
    self.source = source

  def filter(self, record: std_logging.LogRecord) -> bool:
    """Attach the configured source label to a log record.

    Args:
      record (std_logging.LogRecord): Record being prepared for formatting.

    Returns:
      bool: Always ``True`` so the record is retained.
    """
    record.source = self.source
    return True


def _configured_level(name: str, configured: str | int) -> str | int:
  """Return the level of a logger, preferring the live levels of runtime.yaml over the configured one.

  Args:
    name (str): Logger name without the ``hassapps.`` prefix.
    configured (str | int): Level from the project or app configuration.

  Returns:
    str | int: The live level for the engine, health and integration loggers, otherwise ``configured``.
  """
  if not _levels:
    return configured
  if name in ("engine", "health"):
    return _levels["engine"]
  if name == "engine.runtime":
    return _levels["runtime"]
  if name.startswith("integration."):
    return _levels["integration_levels"].get(name.removeprefix("integration."), _levels["integrations"])
  return configured


def _log_path(store: ProjectStore, filename: str) -> Path:
  """Resolve a configured log filename below the project log directory.

  Args:
    store (ProjectStore): Store providing the absolute log directory.
    filename (str): Log filename; leading path separators are removed.

  Returns:
    Path: Absolute path for the log file.
  """
  return store.log_dir / filename.lstrip("/\\")


def _configure_library_loggers(logs: dict[str, Any], store: ProjectStore) -> None:
  """Apply ``engine.logs.external_libraries`` to the third-party loggers.

  Each library gets a ``level`` (default WARNING) and, optionally, an ``integration`` log that receives its records.

  Args:
    logs (dict[str, Any]): The ``engine.logs`` settings.
    store (ProjectStore): Project paths and logging defaults.

  Raises:
    ValueError: ``external_libraries`` is not a mapping of mappings.
  """
  libraries = logs.get("external_libraries") or {}
  if not isinstance(libraries, dict) or not all(isinstance(item, dict) for item in libraries.values()):
    raise ValueError("engine.logs.external_libraries must map each library name to a mapping with 'level' and 'integration'")
  for name, setting in libraries.items():
    logger = std_logging.getLogger(name)
    logger.setLevel(parse_level(_levels.get("libraries", {}).get(name, setting.get("level", "WARNING"))))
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
    integration (str): Name of the integration whose log receives the records."""

  def __init__(self, store: ProjectStore, integration: str) -> None:
    """Create a handler that routes records to one integration log.

    Args:
      store (ProjectStore): Project paths and logging defaults.
      integration (str): Name of the integration whose log receives the records.
    """
    super().__init__()
    self.store = store
    self.integration = integration

  def emit(self, record: std_logging.LogRecord) -> None:
    """Forward one record to the logger of the integration."""
    integration_logger(self.store, self.integration).handle(record)
