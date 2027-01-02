"""Reload supervisor: watch the application files and runtime.yaml and apply changes while the engine runs.

Public API:

  - ``ReloadSupervisor(runtime, reload_app, stop_app, load_app_files)``: the file watcher of one engine:

    - ``start()``: remember the modification time of runtime.yaml and start the watch task when the watch interval is above 0
    - ``stop()``: cancel the watch task and wait for it; idempotent
    - ``reload_runtime()``: apply a changed runtime.yaml, the log levels first and then the apps list
    - ``app_modified(file)``: the modification times of an app file and of its YAML file, ``None`` for a missing YAML file
    - ``runtime_modified()``: the modification time of runtime.yaml, or ``None`` when the file does not exist

Settings:

  - ``engine.file_watch_interval``: seconds between checks of the app files and runtime.yaml (default is ``engine.supervisor.file_watch_interval``, then 0,
    which disables watching).

Behavior:

  - The supervisor watches the app files, their YAML files and runtime.yaml. Changed apps are reloaded, new apps are loaded and removed apps
    are stopped. Changed log levels are applied to the running apps. Errors are logged and do not stop the watcher.
  - A failed app reload keeps the previous modification time, so the next cycle tries again.
  - A level error in runtime.yaml is logged and the current levels stay.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

# OWN MODULES
from ..app import App
from ..config_file import app_yaml_path, load_yaml
from ..log_setup import apply_log_levels, parse_level, read_log_levels
from .runtime import Runtime

ReloadApp = Callable[..., Awaitable[App]]
StopApp = Callable[..., Awaitable[None]]
LoadAppFiles = Callable[[str | Path, list[str]], Awaitable[Any]]


# =============================================================================
# CLASSES
# =============================================================================
class ReloadSupervisor:
  """Watch the application files and runtime.yaml of an engine and reload what changed.

  Attributes:
    runtime (Runtime): Shared engine state.
    _reload_app (ReloadApp): Internal. Coroutine function ``reload_app(name)`` of the engine.
    _stop_app (StopApp): Internal. Coroutine function ``stop_app(name)`` of the engine.
    _load_app_files (LoadAppFiles): Internal. Coroutine function ``(app_dir, files)`` that loads and registers app files.
    _task (asyncio.Task[None] | None): Internal. Watch task; None when not running.
    _app_times (dict[str, tuple[float, float | None]]): Internal. Last seen modification times of the app file and its YAML file per app.
    _unreadable (set[str]): Internal. Apps whose file could not be checked; each is warned about once until it can be read again.
    _config_time (float | None): Internal. Last seen modification time of runtime.yaml for the apps list; None before the first check.
    _levels_time (float | None): Internal. Last seen modification time of runtime.yaml for the log levels.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, runtime: Runtime, reload_app: ReloadApp, stop_app: StopApp, load_app_files: LoadAppFiles) -> None:
    """Create the supervisor of one engine.

    Args:
      runtime: Shared engine state.
      reload_app: Coroutine function that reloads an app by name.
      stop_app: Coroutine function that stops an app by name.
      load_app_files: Coroutine function that loads and registers the app files of the apps list.
    """
    self.runtime = runtime
    self._reload_app = reload_app
    self._stop_app = stop_app
    self._load_app_files = load_app_files
    self._task: asyncio.Task[None] | None = None
    self._app_times: dict[str, tuple[float, float | None]] = {}
    self._unreadable: set[str] = set()
    self._config_time: float | None = None
    self._levels_time: float | None = None

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def start(self) -> None:
    """Remember the modification time of runtime.yaml and start the watch task when the watch interval is above 0."""
    self._levels_time = self._config_time = self.runtime_modified()
    if self.runtime.settings.file_watch_interval(0.0) > 0:
      self._task = asyncio.create_task(self._watch())

  async def stop(self) -> None:
    """Cancel the watch task and wait for it; calling it again does nothing."""
    if self._task is not None:
      self._task.cancel()
      await asyncio.gather(self._task, return_exceptions=True)
      self._task = None

  def app_modified(self, file: Path) -> tuple[float, float | None]:
    """Return the modification times of an app file and of its optional YAML file.

    Args:
      file: Source file of the app.

    Returns:
      tuple[float, float | None]: Modification time of the file and of its YAML file; None when the YAML file is absent.

    Raises:
      OSError: The app file cannot be read.
    """
    try:
      yaml_modified: float | None = app_yaml_path(file).stat().st_mtime
    except FileNotFoundError:
      yaml_modified = None
    return file.stat().st_mtime, yaml_modified

  def runtime_modified(self) -> float | None:
    """Return the modification time of runtime.yaml, or None when the file does not exist.

    Returns:
      float | None: Modification time in seconds, or None when the file is absent.
    """
    try:
      return self.runtime.store.runtime_path.stat().st_mtime
    except OSError:
      return None

  async def reload_runtime(self) -> None:
    """Apply a changed runtime.yaml: the log levels first, then the apps list.

    A level error is logged and the current levels stay. Configuration errors are logged and do not interrupt the supervisor.
    """
    runtime = self.runtime
    modified = await asyncio.to_thread(self.runtime_modified)
    if modified is None or (modified == self._config_time and modified == self._levels_time):
      return
    path = runtime.store.runtime_path
    try:
      config = await asyncio.to_thread(load_yaml, path)
    except (OSError, ValueError) as error:
      self._config_time = self._levels_time = modified
      runtime.logger.error("Reload of runtime.yaml failed: %s", error)
      return
    from .file_loader import parse_apps

    if modified != self._levels_time:
      self._levels_time = modified
      try:
        _, app_levels = parse_apps(config, runtime.store.app_dir)
        levels = read_log_levels(runtime.store, config.get("log_levels") or {})
      except ValueError as error:
        runtime.logger.error("Reload of the log levels failed, levels unchanged: %s", error)
      else:
        apply_log_levels(levels)
        runtime.app_levels = app_levels
        self._apply_app_levels()
        runtime.logger.info("Log levels reloaded")
    if modified == self._config_time:
      return
    try:
      configured, _ = parse_apps(config, runtime.store.app_dir)
      configured_paths = {(runtime.store.app_dir / item).resolve() for item in configured}
      existing = {entry.file.resolve() for entry in runtime.apps.values() if entry.file is not None}
      runtime.logger.debug("runtime.yaml changed: configured=%s running=%d", configured, len(existing))
      for relative in configured:
        path = (runtime.store.app_dir / relative).resolve()
        if path not in existing:
          await self._load_app_files(runtime.store.app_dir, [relative])
      for name, entry in tuple(runtime.apps.items()):
        if entry.file is not None and entry.file.resolve() not in configured_paths:
          await self._stop_app(name)
          del runtime.apps[name]
      self._config_time = modified
    except Exception:  # pylint: disable=broad-exception-caught
      runtime.logger.exception("Reload of runtime.yaml failed")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _watch(self) -> None:
    """Check runtime.yaml, the app files and their YAML files every watch interval until the engine stops."""
    runtime = self.runtime
    interval = runtime.settings.file_watch_interval(10.0)
    while not runtime.stopping:
      await asyncio.sleep(interval)
      await self.reload_runtime()
      for name, entry in tuple(runtime.apps.items()):
        filename = entry.file or Path(inspect.getfile(entry.app_type))
        path = Path(filename)
        try:
          modified = await asyncio.to_thread(self.app_modified, path)
        except OSError as error:
          if name not in self._unreadable:
            self._unreadable.add(name)
            runtime.logger.warning("Cannot check app file %s of %s for changes: %s", path, name, error)
          continue
        self._unreadable.discard(name)
        previous = self._app_times.setdefault(name, modified)
        if modified != previous:
          try:
            await self._reload_app(name)
            self._app_times[name] = modified
          except Exception:  # pylint: disable=broad-exception-caught
            runtime.logger.exception("Reload of app %s failed", name)

  def _apply_app_levels(self) -> None:
    """Set the level of the logger of every running app."""
    runtime = self.runtime
    for entry in runtime.apps.values():
      if entry.context is not None and entry.context.logger is not None:
        entry.context.logger.setLevel(parse_level(runtime.app_level(entry)))
