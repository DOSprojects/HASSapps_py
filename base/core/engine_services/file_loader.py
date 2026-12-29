"""File loader: load applications and integrations from project configuration.

The loader validates configured paths and names, imports components, and starts configured integrations. Modules are plain libraries that
apps import; they are not configured.

Public API:

  - ``load_configured_apps(engine, app_dir, config_path)``: read the ``apps`` list of the YAML file and load its application files.
  - ``parse_apps(config, app_dir)``: return the files in load order and the log level per resolved file path.
  - ``load_app_files(engine, app_dir, files)``: import each file and register every ``App`` subclass it defines.
  - ``get_configured_component_names(store, section, group)``: the configured names of one group.
  - ``load_component(kind, name, group, directory)``: import one core or project integration.
  - ``start_configured_integrations(engine, store)``: import the configured integrations and start those that expose ``start_from_config``.

Settings:

  - ``apps``: a list in runtime.yaml, required. An entry is a file path, or a mapping with ``file`` and an optional ``log_level``.
    Relative paths are resolved against ``app_dir``.
  - ``integrations.core`` and ``integrations.project``: lists of integration names, started in that order and in their listed order.

Behavior:

  - A file that is missing, fails to import, defines no ``App`` subclass or fails in ``initialize`` is logged with its traceback and recorded in
    ``engine.failed_apps``. The remaining files still load. A later successful load removes the failure.
  - Each ``App`` subclass defined in an app file is registered under its class name.
  - Core integrations are imported as ``integrations.<name>``. Project integrations are taken from ``<name>/__init__.py`` or ``<name>.py`` in the
    project integration directory and fail with ``ImportError`` when absent.
  - ``start_from_config(engine, store)`` of an integration is called synchronously.
  - ``parse_apps`` raises ``ValueError`` for a missing ``apps`` list, an invalid entry or an unknown log level.
    ``get_configured_component_names`` raises it when a group is not a list of strings.
  - The YAML file is read in a worker thread so that the event loop is not blocked.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

# OWN MODULES
from ..app import App
from ..config_file import load_yaml
from ..engine import Engine
from ..logging import parse_level
from ..project_store import ProjectStore


# =============================================================================
# APPLICATION LOADING
# =============================================================================
async def load_app_files(engine: Engine, app_dir: str | Path, files: list[str]) -> list[App]:
  """Load configured application files and register every App subclass they define.

  Args:
    engine (Engine): Engine that registers and starts discovered application classes.
    app_dir (str | Path): Base directory used to resolve relative application files.
    files (list[str]): Application file paths listed in configuration, in load order.

  Returns:
    list[App]: Newly registered and initialized application instances.

  A file that is missing, fails to import, defines no App subclass or fails in ``initialize`` is logged with its traceback
  and recorded in ``engine.failed_apps``. The remaining files still load.
  """
  loaded: list[App] = []
  for configured_file in files:
    path = Path(configured_file)
    if not path.is_absolute():
      path = Path(app_dir) / path
    path = path.resolve()
    try:
      loaded.extend(await _load_app_file(engine, path))
      engine.failed_apps.pop(str(path), None)
    except Exception as error:  # pylint: disable=broad-exception-caught
      engine.failed_apps[str(path)] = f"{type(error).__name__}: {error}"
      engine._logger.exception("Failed to load app file %s", path)
  return loaded


async def _load_app_file(engine: Engine, path: Path) -> list[App]:
  """Import one app file and register every App subclass it defines."""
  if not path.is_file():
    raise FileNotFoundError(f"Configured app file does not exist: {path}")
  module = _import_module_from_file(path)
  app_types = [
    app_type for _, app_type in inspect.getmembers(module, inspect.isclass) if issubclass(app_type, App) and app_type is not App and app_type.__module__ == module.__name__
  ]
  if not app_types:
    raise ValueError(f"Configured app file defines no App subclass: {path}")
  loaded: list[App] = []
  for app_type in app_types:
    loaded_app = await engine.register_app(app_type.__name__, app_type, file=path)
    loaded.append(loaded_app)
  return loaded


def parse_apps(config: dict[str, Any], app_dir: str | Path) -> tuple[list[str], dict[Path, str]]:
  """Read the ``apps`` list of runtime.yaml: plain file paths, or mappings with ``file`` and an optional ``log_level``.

  Args:
    config (dict[str, Any]): Parsed runtime.yaml.
    app_dir (str | Path): Base directory used to resolve relative application files.

  Returns:
    tuple[list[str], dict[Path, str]]: The files in load order, and the log level per resolved file path.

  Raises:
    ValueError: ``apps`` is missing, an entry is invalid or a level is unknown.
  """
  items = config.get("apps")
  if not isinstance(items, list):
    raise ValueError("Missing required configuration: apps: [...] in runtime.yaml")
  files: list[str] = []
  levels: dict[Path, str] = {}
  for item in items:
    if isinstance(item, str):
      files.append(item)
    elif isinstance(item, dict) and isinstance(item.get("file"), str):
      files.append(item["file"])
      if item.get("log_level"):
        parse_level(str(item["log_level"]))
        levels[(Path(app_dir) / item["file"]).resolve()] = str(item["log_level"])
    else:
      raise ValueError(f"apps entries must be a file path or a mapping with a file, got {item!r}")
  return files, levels


async def load_configured_apps(engine: Engine, app_dir: str | Path, config_path: str | Path) -> list[App]:
  """Read the configured ``apps`` list from YAML and load its application files.

  Args:
    engine (Engine): Engine that registers and starts applications.
    app_dir (str | Path): Base directory used to resolve relative application files.
    config_path (str | Path): YAML file containing the required ``apps`` list.

  Returns:
    list[App]: Newly registered and initialized application instances.

  Raises:
    FileNotFoundError: The YAML file or one of its application files is missing.
    ValueError: ``apps`` is invalid or a file defines no App subclass.
  """
  config = await asyncio.to_thread(load_yaml, config_path)
  files, engine.app_levels = parse_apps(config, app_dir)
  return await load_app_files(engine, app_dir, files)


# =============================================================================
# COMPONENT LOADING
# =============================================================================
def get_configured_component_names(store: ProjectStore, section: str, group: str) -> list[str]:
  """Return configured component names from one section and group.

  Args:
    store (ProjectStore): Resolved project configuration.
    section (str): Configuration section, ``integrations``.
    group (str): Component group, either ``core`` or ``project``.

  Returns:
    list[str]: Component names in their configured order.

  Raises:
    ValueError: The selected group is not a list of strings.
  """
  names = store.config.get(section, {}).get(group, [])
  if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
    raise ValueError(f"[{section}].{group} must be a list of strings")
  return names


def load_component(kind: str, name: str, group: str, directory: Path) -> ModuleType:
  """Import one core or project integration.

  Args:
    kind (str): Component category, ``integrations``.
    name (str): Component name to import.
    group (str): Source group, either ``core`` or ``project``.
    directory (Path): Project directory searched for project components.

  Returns:
    ModuleType: Imported component module.

  Raises:
    ImportError: The component cannot be found or its import fails.
  """
  if group == "core":
    try:
      return importlib.import_module(f"{kind}.{name}")
    except ImportError as error:
      raise ImportError(f"Cannot import core {kind[:-1]} {name!r}: {error}") from error
  alias = f"project_{kind}_{name}"
  for path in (directory / name / "__init__.py", directory / f"{name}.py"):
    if path.is_file():
      locations = [str(path.parent)] if path.name == "__init__.py" else None
      spec = importlib.util.spec_from_file_location(alias, path, submodule_search_locations=locations)
      if spec is None or spec.loader is None:
        break
      module = importlib.util.module_from_spec(spec)
      sys.modules[alias] = module
      spec.loader.exec_module(module)
      return module
  raise ImportError(f"Cannot find project {kind[:-1]} {name!r} in {directory}")


def start_configured_integrations(engine: Engine, store: ProjectStore) -> None:
  """Import configured integrations and start those exposing ``start_from_config``.

  Args:
    engine (Engine): Engine that owns integrations started from configuration.
    store (ProjectStore): Resolved configuration containing integration names and directories.

  Raises:
    ValueError: A configured integration group is not a list of strings.
    ImportError: A configured integration cannot be found or imported.
  """
  integration_log = getattr(engine, "integration_logger", None)
  for group in ("core", "project"):
    for name in get_configured_component_names(store, "integrations", group):
      module = load_component("integrations", name, group, store.integration_dir)
      start = getattr(module, "start_from_config", None)
      if callable(start):
        start(engine, store)
        (integration_log(name) if integration_log else engine._logger).info("Integration %s started", name)


# =============================================================================
# DYNAMIC IMPORT HELPERS
# =============================================================================
def _import_module_from_file(path: Path) -> ModuleType:
  """Load one Python application source file under a generated module name.

  Args:
    path (Path): Python source file to import.

  Returns:
    ModuleType: Dynamically imported module object.

  Raises:
    ImportError: Python cannot create a loader for the file.
  """
  module_name = "hassapps_project_" + re.sub(r"\W+", "_", str(path))
  spec = importlib.util.spec_from_file_location(module_name, path)
  if spec is None or spec.loader is None:
    raise ImportError(f"Cannot load app file: {path}")
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def _get_app_type_from_file(path: Path, class_name: str) -> type[App]:
  """Find a named App subclass in an application source file.

  Args:
    path (Path): Python source file to inspect.
    class_name (str): Application class name expected in the source file.

  Returns:
    type[App]: Application subclass found in the source file.

  Raises:
    ValueError: The named object is not a concrete App subclass.
  """
  module = _import_module_from_file(path)
  app_type = getattr(module, class_name, None)
  if not inspect.isclass(app_type) or not issubclass(app_type, App) or app_type is App:
    raise ValueError(f"Configured app file no longer defines App subclass '{class_name}': {path}")
  return app_type
