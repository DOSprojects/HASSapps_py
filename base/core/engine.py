"""Engine: coordinate application lifecycles, events, callbacks, and health supervision.

The engine runs asynchronous triggers and named events while serializing callbacks per application and supervising runtime health.

Public API:

  - ``Engine(store=None, worker_count=8)``: the runtime. ``worker_count`` bounds the shared thread pool for synchronous callbacks.
  - ``EngineEvent``: immutable named event (``name``, ``data``).
  - ``AppEntry``: registration and runtime state of one application (type, config, instance, context, stats, source file).
  - Lifecycle:

    - ``run_engine()``: dispatch queued events and run the health and reload supervisors until the shutdown sentinel arrives
    - ``stop_engine()``: stop the apps and integrations, cancel the supervisors and drain the callback tasks; idempotent
    - ``register_app(name, app_type, file=None)``: create, initialize and return an app; the name must be unique
    - ``start_app(name)``, ``stop_app(name, timeout=None)``, ``reload_app(name, timeout=None)``
  - Events:

    - ``fire_event(name, data=None)``: queue a named event; ignored once shutdown has begun
    - ``add_event_listener(app_name, event_name, callback)``: returns a listener id
    - ``remove_event_listener(listener_id)``: an unknown id is ignored
  - Health:

    - ``health_snapshot(live=None)``: apps, callback counters (``triggers``), ``links`` and ``failed_apps``
    - ``health_command("app:restart")`` and ``health_command("app:snapshot")``
    - ``add_health_hook(key, callback)``, ``remove_health_hook(key)``: callbacks that receive each snapshot, synchronous or asynchronous
    - ``check_health()``: restart at most one stalled app
    - ``heartbeat(app)``: record that an app is alive
  - Links:

    - ``link_expect``, ``link_ok``, ``link_fail``, ``link_unavailable``, ``link_reconnect``, ``link_retry``, ``link_remove``, ``link_snapshot``
    - ``link_event(name, event, message="")``: ``ok``, ``fail``, ``retry`` or ``reconnect``, for pipeline steps
  - ``integrations``: started integrations by name, copied into the state of each app at start.
  - ``failed_apps``: error text by app file that failed to load.
  - ``app_levels``: log level by resolved app file, from runtime.yaml.
  - ``integration_logger(name)``: the log ``integrations/<name>.log``.

Settings:

  - ``engine.max_queued_per_app``: queued plus running callbacks allowed per app (default 50; 0 or less means no limit).
  - ``engine.file_watch_interval``: seconds between checks of the app files and runtime.yaml (default is ``engine.supervisor.file_watch_interval``, then 0,
    which disables watching).
  - ``engine.supervisor`` holds the numbers below:

    - ``shutdown_timeout``: seconds for the whole shutdown (default 8)
    - ``shutdown_grace``: seconds active callbacks may keep running during shutdown (default 5)
    - ``scheduler_interval``: seconds between health cycles (default 60)
    - ``startup_check_delay``: seconds before the first health cycle (default 0)
    - ``log_interval``: health cycles between the status lines in the health log (default 10)
    - ``restart_delay``: seconds before a stalled app is restarted again (default 120)
    - ``restart_lock_timeout``: seconds a restart waits for the app lock (default 30)
    - ``restart_throttle``: factor applied to the restart delay after each restart (default 2)
    - ``restart_max``: upper bound of the restart delay in seconds (default 7200)
  - ``logs.log_health`` and ``logs.log_level``: file and level of the health log (defaults ``health.log`` and ``INFO``).
  - The ``AppConfig`` of an app holds ``heartbeat_timeout`` and ``lastrun_timeout``. The sibling YAML file of an app file overrides its settings.

Events:

  - ``app_control``: handled by the engine itself. Payload ``app`` (the app name) and ``action`` (``start``, ``stop`` or ``reload``);
    an unknown app or action is logged as an error.
  - ``state_changed``: matched by ``TrigState`` listeners on the payload key ``entity``, and the value of ``new`` against the wanted state
    (a callable must return ``True``). ``min_interval`` of the trigger drops the events that arrive within the interval.
  - Any other name is delivered to the ``TrigEvent`` listeners with that exact name. The callback receives the payload dictionary.

Behavior:

  - One event loop does the work. Synchronous callbacks run in the bounded shared thread pool, asynchronous ones as loop tasks. Neither blocks the loop.
  - Callbacks of one app never overlap: each holds ``app_lock`` for the whole call, also while it awaits. Other apps continue.
  - A callback queued for an app that has stopped is discarded. When the queue limit is reached the event is dropped with a warning.
  - A callback exception is logged with the app logger. It is counted as ``error``, unless it has a ``stop_type`` of ``soft``, ``silent`` or ``spawn``.
    ``soft`` is logged as info and ``silent`` as debug.
  - Timers and scheduled triggers enqueue their callback through the same queue and stop when the app is no longer active.
    A ``TrigTask`` receives a ``cancel`` event in its payload that is set when the trigger is cancelled.
  - ``stop_app`` waits for the active callback (at most ``timeout`` seconds, otherwise it raises ``AppLockTimeout``), calls ``terminate``, cancels
    the triggers and closes the app logger. ``reload_app`` reloads the source file and settings, and restores the old ones when that fails.
  - The health supervisor reloads a stalled app. The restart delay grows by ``restart_throttle`` up to ``restart_max`` and resets when the app is healthy.
    A restart that fails sets the status ``restart_failed``.
  - A hook exception is logged and does not stop the health loop. Each cycle touches ``heartbeat`` in the log directory.
    The daily counter baseline is reset when the local day changes.
  - The reload supervisor watches the app files, their YAML files and runtime.yaml. Changed apps are reloaded, new apps are loaded and removed apps
    are stopped. Changed log levels are applied. Errors are logged.
  - Shutdown steps share one deadline. A step that does not finish in time is abandoned with a warning. Callbacks still running after the grace period
    are cancelled.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import datetime as dt
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

# OWN MODULES
from .app import App, AppConfig, AppContext, delete_all_handles
from .config_file import app_yaml_path, load_yaml, merge_settings
from .entities import Entities
from .health import AppLockTimeout, AppStats, LinkRegistry, StopType
from .logging import apply_log_levels, build_app_logger, close_logger, integration_logger, parse_level, read_log_levels
from .project_store import ProjectStore, SecretError, resolve_secrets
from .triggers import Callback, TrigAfter, TrigAt, TrigDaily, TrigEvent, TrigEvery, Trigger, TrigState, TrigTask

# =============================================================================
# GLOBALS
# =============================================================================


# =============================================================================
# EVENT AND APPLICATION REGISTRATION
# =============================================================================
@dataclass(frozen=True)
class EngineEvent:
  """Immutable named event queued for matching application listeners.

  Attributes:
    name (str): Event name used to select listeners.
    data (dict[str, Any]): Event payload shared with matching callbacks.
  """

  name: str
  data: dict[str, Any]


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


# =============================================================================
# Engine class for managing application lifecycle and event dispatch
# =============================================================================
class Engine:
  """Coordinate application instances, triggers, events, and runtime supervision.

  The engine owns one event loop, dispatches blocking callbacks through a shared executor, and keeps callbacks from the same application serialized.

  Attributes:
    store (ProjectStore): Project configuration and paths.
    apps (dict[str, AppEntry]): Registered applications by name, including their instance, context and statistics.
    integrations (dict[str, Any]): Started integrations by name, shared with applications through their context.
    links (LinkRegistry): Health registry of external links (connections and message streams) reported by integrations.
    running (bool): True while the engine event loop is processing events.
    stopping (bool): True once shutdown has begun; background loops exit and new work is refused.
    _events (asyncio.Queue[EngineEvent | None]): Queue of events waiting for dispatch; None signals the dispatcher to stop.
    _listeners (dict[int, tuple[str, Trigger, Callback]]): Active listeners by id, each with its application name, trigger and callback.
    _listener_next (dict[int, float]): Monotonic time before which a state trigger with ``min_interval`` accepts no further event, by listener id.
    _next_listener_id (int): Counter used to assign the next listener id.
    _callback_tasks (set[asyncio.Task[None]]): Callback tasks currently running; awaited or cancelled on shutdown.
    _pending_callbacks (dict[str, int]): Number of queued or running callbacks per application, used for the max_queued_per_app limit.
    _health_task (asyncio.Task[None] | None): Background health supervisor task; None when not running.
    _reload_task (asyncio.Task[None] | None): Background task that watches app files and the apps config for changes; None when not running.
    _health_hooks (dict[str, Callable[[Engine, dict[str, Any]], Any]]): Callbacks by key that receive each health snapshot.
    _tmodified_appfile (dict[str, tuple[float, float | None]]): Last seen modification times of the app file and its YAML file per app, used to detect changes for hot reload.
    _tmodified_cfgfile (float | None): Last seen modification time of the apps config file; None before the first check.
    _stats_day (dt.date): Local calendar day used as the baseline for daily statistics.
    _health_live (bool): Flag toggled on every health cycle so consumers can see that the supervisor is alive.
    _executor (ThreadPoolExecutor): Shared thread pool that runs synchronous callbacks.
    _logger (logging.Logger): Engine logger, "hassapps.engine".
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, store: ProjectStore | None = None, worker_count: int = 8) -> None:
    """Create an engine with project configuration and a shared callback executor.

    Args:
      store (ProjectStore | None): Project configuration and paths; the default store uses the current directory.
      worker_count (int): Maximum number of worker threads for synchronous callbacks; must be positive.
    """
    self.store = store or ProjectStore.default(".")
    self.apps: dict[str, AppEntry] = {}
    self.failed_apps: dict[str, str] = {}
    self.integrations: dict[str, Any] = {}
    self.links = LinkRegistry()
    self.running = False
    self.stopping = False
    self._events: asyncio.Queue[EngineEvent | None] = asyncio.Queue()
    self._listeners: dict[int, tuple[str, Trigger, Callback]] = {}
    self._listener_next: dict[int, float] = {}
    self._next_listener_id = 0
    self._callback_tasks: set[asyncio.Task[None]] = set()
    self._pending_callbacks: dict[str, int] = {}
    self._health_task: asyncio.Task[None] | None = None
    self._reload_task: asyncio.Task[None] | None = None
    self._health_hooks: dict[str, Callable[[Engine, dict[str, Any]], Any]] = {}
    self._tmodified_appfile: dict[str, tuple[float, float | None]] = {}
    self.app_levels: dict[Path, str] = {}
    self._tmodified_cfgfile: float | None = None
    self._tmodified_levels: float | None = None
    self._stats_day = dt.datetime.now().date()
    self._health_live = False
    self._executor = ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="hassapps")
    self._logger = logging.getLogger("hassapps.engine")

  def integration_logger(self, name: str) -> logging.Logger:
    """Return the log of one integration, ``integrations/<name>.log``."""
    return integration_logger(self.store, name)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Engine lifecycle management
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def run_engine(self) -> None:
    """Process queued events and supervise reload and health tasks until a sentinel is received.

    Raises:
      asyncio.CancelledError: If the engine task is cancelled while waiting for events.
    """
    self.running = True
    self.stopping = False
    self._tmodified_levels = self._tmodified_cfgfile = self._runtime_modified()
    self._health_task = asyncio.create_task(self._health_loop())
    if self._file_watch_interval(0.0) > 0:
      self._reload_task = asyncio.create_task(self._watch_and_reload())
    try:
      while True:
        event = await self._events.get()
        if event is None:
          break
        if event.name == "app_control":
          await self._on_app_control(event.data)
          continue
        for listener_id, (app_name, trigger, callback) in tuple(self._listeners.items()):
          if self._trigger_matches_event(trigger, event) and self._interval_elapsed(listener_id, trigger):
            self._schedule_callback(app_name, callback, event.data)
    finally:
      self.running = False
      if self._health_task is not None:
        self._health_task.cancel()
        await asyncio.gather(self._health_task, return_exceptions=True)
        self._health_task = None
      if self._reload_task is not None:
        self._reload_task.cancel()
        await asyncio.gather(self._reload_task, return_exceptions=True)
        self._reload_task = None

  async def stop_engine(self) -> None:
    """Stop applications and integrations, cancel supervisors, and drain callback tasks.

    The operation is idempotent and wakes ``run_engine`` by enqueueing its shutdown sentinel.
    """
    if self.stopping:
      return
    self.stopping = True
    if self._health_task is not None:
      self._health_task.cancel()
      await asyncio.gather(self._health_task, return_exceptions=True)
      self._health_task = None
    if self._reload_task is not None:
      self._reload_task.cancel()
      await asyncio.gather(self._reload_task, return_exceptions=True)
      self._reload_task = None
    deadline = asyncio.get_running_loop().time() + self._get_supervisor_setting("shutdown_timeout", 8.0)
    await self._within("callbacks", self._shutdown_callbacks(self._get_supervisor_setting("shutdown_grace", 5.0)), deadline)
    for name in tuple(self.apps):
      await self._within(f"app {name}", self.stop_app(name), deadline)
    for integration_name, integration in tuple(self.integrations.items()):
      stop = getattr(integration, "stop", None)
      if stop is not None:
        await self._within(f"integration {integration_name}", self._call_stop(stop), deadline)
    self.integrations.clear()
    self._events.put_nowait(None)
    if self._callback_tasks:
      await self._within("callback tasks", asyncio.gather(*tuple(self._callback_tasks), return_exceptions=True), deadline)
    self._executor.shutdown(wait=False, cancel_futures=True)

  async def _within(self, label: str, work: Awaitable[Any], deadline: float) -> None:
    """Wait for one shutdown step until ``deadline``, and log a warning when it does not finish.

    Args:
      label (str): Name of the step used in the warning.
      work (Awaitable[Any]): Shutdown step to run.
      deadline (float): Event loop time at which the step is abandoned; every step gets at least 0.1 s.
    """
    remaining = max(deadline - asyncio.get_running_loop().time(), 0.1)
    try:
      await asyncio.wait_for(work, remaining)
    except TimeoutError:
      self._logger.warning("Shutdown abandoned %s: not finished within the shutdown timeout", label)
    except Exception:
      self._logger.exception("Shutdown step %s failed", label)

  @staticmethod
  async def _call_stop(stop: Callable[[], Any]) -> None:
    """Call an integration ``stop`` that may be synchronous or asynchronous."""
    result = stop()
    if inspect.isawaitable(result):
      await result

  async def _on_app_control(self, data: dict[str, Any]) -> None:
    """Apply a queued start, stop, or reload command to an application.

    Args:
      data (dict[str, Any]): Control payload containing string ``app`` and ``action`` values.
    """
    name = data.get("app")
    action = data.get("action")
    if not isinstance(name, str) or name not in self.apps:
      self._logger.error("app_control unknown app: %s", name)
      return
    try:
      if action == "start":
        await self.start_app(name)
      elif action == "stop":
        await self.stop_app(name)
      elif action == "reload":
        await self.reload_app(name)
      else:
        self._logger.error("app_control unknown action: %s", action)
    except Exception:  # pylint: disable=broad-exception-caught
      self._logger.exception("app_control failed for %s", name)

  async def _shutdown_callbacks(self, grace: float) -> None:
    """Let active callbacks finish for ``grace`` seconds, discard queued ones, then cancel the rest.

    Args:
      grace (float): Seconds active callbacks may keep running during shutdown.
    """
    for entry in self.apps.values():
      if entry.context is not None:
        entry.context.active = False
    tasks = tuple(self._callback_tasks)
    if not tasks:
      return
    _, pending = await asyncio.wait(tasks, timeout=grace)
    for task in pending:
      task.cancel()
    if pending:
      self._logger.warning("Shutdown cancelled %s callback(s) still running after %s s", len(pending), grace)
      await asyncio.gather(*pending, return_exceptions=True)

  def _get_supervisor_setting(self, key: str, default: float) -> float:
    """Return one numeric engine supervisor setting.

    Args:
      key (str): Setting name under ``[engine.supervisor]``.
      default (float): Fallback value used when the setting is absent.

    Returns:
      float: Configured setting converted to a floating-point value.
    """
    supervisor = self.store.config.get("engine", {}).get("supervisor", {})
    return float(supervisor.get(key, default))

  def _file_watch_interval(self, default: float) -> float:
    """Return the configured source-file watch interval in seconds.

    Args:
      default (float): Fallback interval in seconds when no configuration value is present.

    Returns:
      float: Configured or fallback polling interval in seconds.
    """
    engine = self.store.config.get("engine", {})
    return float(engine.get("file_watch_interval", self._get_supervisor_setting("file_watch_interval", default)))

  async def _app_config(self, app_type: type[App], file: Path | None) -> AppConfig:
    """Return the ``AppConfig`` of an app type with the settings of its optional YAML file merged over the defaults in code.

    Args:
      app_type (type[App]): App class that supplies the default configuration.
      file (Path | None): Source file of the app; its sibling ``.yaml`` file holds the overrides. None means no overrides.

    Raises:
      ValueError: The YAML file is invalid, has unknown settings, or refers to a secret that is not configured.
    """
    config = app_type.app_config()
    if file is None:
      return config
    path = app_yaml_path(file)
    if not await asyncio.to_thread(path.is_file):
      return config
    overrides = await asyncio.to_thread(load_yaml, path)
    try:
      overrides = resolve_secrets(overrides, self.store.secrets)
    except SecretError as error:
      raise ValueError(f"{path.name}: {error}") from None
    return replace(config, settings=merge_settings(config.settings, overrides, path.name))

  def _app_modified(self, file: Path) -> tuple[float, float | None]:
    """Return the modification times of an app file and of its optional YAML file (None when absent)."""
    try:
      yaml_modified: float | None = app_yaml_path(file).stat().st_mtime
    except OSError:
      yaml_modified = None
    return file.stat().st_mtime, yaml_modified

  async def _watch_and_reload(self) -> None:
    """Watch configured application files, their YAML files and runtime.yaml, reloading changed applications."""
    interval = self._file_watch_interval(10.0)
    while not self.stopping:
      await asyncio.sleep(interval)
      await self._reload_runtime()
      for name, entry in tuple(self.apps.items()):
        filename = entry.file or Path(inspect.getfile(entry.app_type))
        path = Path(filename)
        try:
          modified = await asyncio.to_thread(self._app_modified, path)
        except OSError:
          continue
        previous = self._tmodified_appfile.setdefault(name, modified)
        if modified != previous:
          try:
            await self.reload_app(name)
            self._tmodified_appfile[name] = modified
          except Exception:  # pylint: disable=broad-exception-caught
            self._logger.exception("Reload of app %s failed", name)

  def _runtime_modified(self) -> float | None:
    """Return the modification time of runtime.yaml, or None when the file does not exist."""
    try:
      return self.store.runtime_path.stat().st_mtime
    except OSError:
      return None

  def _app_level(self, entry: AppEntry) -> str:
    """Return the log level of an app: the level listed in runtime.yaml for its file, else its own ``AppConfig`` level."""
    if entry.file is not None:
      return self.app_levels.get(entry.file.resolve(), entry.config.log_level)
    return entry.config.log_level

  def _apply_app_levels(self) -> None:
    """Set the level of the logger of every running app."""
    for entry in self.apps.values():
      if entry.context is not None and entry.context.logger is not None:
        entry.context.logger.setLevel(parse_level(self._app_level(entry)))

  async def _reload_runtime(self) -> None:
    """Apply a changed runtime.yaml: the log levels first, then the apps list.

    A level error is logged and the current levels stay. Configuration errors are logged and do not interrupt the reload supervisor.
    """
    modified = await asyncio.to_thread(self._runtime_modified)
    if modified is None or (modified == self._tmodified_cfgfile and modified == self._tmodified_levels):
      return
    path = self.store.runtime_path
    try:
      config = await asyncio.to_thread(load_yaml, path)
    except (OSError, ValueError) as error:
      self._tmodified_cfgfile = self._tmodified_levels = modified
      self._logger.error("Reload of runtime.yaml failed: %s", error)
      return
    from .loader import load_app_files, parse_apps

    if modified != self._tmodified_levels:
      self._tmodified_levels = modified
      try:
        _, app_levels = parse_apps(config, self.store.app_dir)
        levels = read_log_levels(self.store, config.get("log_levels") or {})
      except ValueError as error:
        self._logger.error("Reload of the log levels failed, levels unchanged: %s", error)
      else:
        apply_log_levels(levels)
        self.app_levels = app_levels
        self._apply_app_levels()
        self._logger.info("Log levels reloaded")
    if modified == self._tmodified_cfgfile:
      return
    try:
      configured, _ = parse_apps(config, self.store.app_dir)
      configured_paths = {(self.store.app_dir / item).resolve() for item in configured}
      existing = {entry.file.resolve() for entry in self.apps.values() if entry.file is not None}
      for relative in configured:
        path = (self.store.app_dir / relative).resolve()
        if path not in existing:
          await load_app_files(self, self.store.app_dir, [relative])
      for name, entry in tuple(self.apps.items()):
        if entry.file is not None and entry.file.resolve() not in configured_paths:
          await self.stop_app(name)
          del self.apps[name]
      self._tmodified_cfgfile = modified
    except Exception:  # pylint: disable=broad-exception-caught
      self._logger.exception("Reload of runtime.yaml failed")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Application management
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def register_app(self, name: str, app_type: type[App], file: Path | None = None) -> App:
    """Register an application type, create its instance, and run initialization.

    Args:
      name (str): Unique application name used by events, health reports, and control commands.
      app_type (type[App]): App subclass to instantiate and supervise.
      file (Path | None): Source file of the app, used for hot reload and the per-file log level.

    Returns:
      App: The initialized application instance.

    Raises:
      ValueError: If an application with ``name`` is already registered.
      Exception: If application construction or initialization fails.
    """
    if name in self.apps:
      raise ValueError(f"App '{name}' already registered")
    entry = AppEntry(app_type, await self._app_config(app_type, file))
    entry.file = file
    self.apps[name] = entry
    try:
      return await self.start_app(name)
    except Exception:  # pylint: disable=broad-exception-caught
      del self.apps[name]
      raise

  async def start_app(self, name: str, *, log: bool = True) -> App:
    """Create a registered application instance and run its initialization hook under its lock.

    Args:
      name (str): Registered application name.
      log (bool): Write the ``started`` line; reload passes ``False`` because it logs ``reloaded`` instead.

    Returns:
      App: The initialized application instance.

    Raises:
      KeyError: If ``name`` is not registered.
      RuntimeError: If the application is already running.
      Exception: If construction, logging setup, or initialization fails.
    """
    entry = self.apps[name]
    if entry.app is not None:
      raise RuntimeError(f"App '{name}' already running")
    state: dict[str, Any] = {**self.integrations, "link": self.link_event}
    state["entities"] = Entities(state)  # over the app state, so a backend added to it is found too
    context = AppContext(
      name,
      self,
      entry.config,
      self.store,
      state=state,
      logger=build_app_logger(self.store, replace(entry.config, log_level=self._app_level(entry)), name),
    )
    context.app_lock = asyncio.Lock()
    app = entry.app_type(context)
    entry.context = context
    entry.app = app
    entry.stats.mark_started()
    try:
      async with context.app_lock:
        await self._invoke(app.initialize)
    except Exception:  # pylint: disable=broad-exception-caught
      context.active = False
      close_logger(context.logger)
      entry.app = None
      entry.context = None
      raise
    if log:
      self._logger.info("App %s started", name)
      app.logger.info("Started")
    return app

  async def stop_app(self, name: str, timeout: float | None = None) -> None:  # noqa: ASYNC109
    """Stop an application after its active callback finishes or the lock timeout expires.

    Args:
      name (str): Registered application name.
      timeout (float | None): Maximum seconds to wait for the application lock; ``None`` waits indefinitely.

    Raises:
      KeyError: If ``name`` is not registered.
      AppLockTimeout: If the callback lock is not acquired within ``timeout`` seconds.
      Exception: If termination or trigger cleanup fails.
    """
    entry = self.apps[name]
    if entry.app is None or entry.context is None:
      return
    context = entry.context
    context.active = False
    try:
      if timeout is None:
        await context.app_lock.acquire()
      else:
        await asyncio.wait_for(context.app_lock.acquire(), timeout)
    except TimeoutError as error:
      raise AppLockTimeout(name, float(timeout or 0.0)) from error
    try:
      await self._invoke(entry.app.terminate)
      delete_all_handles(entry.app)
      entry.app.logger.info("Stopped")
    finally:
      context.app_lock.release()
      close_logger(context.logger)
    self._remove_app_listeners(name)
    entry.app = None
    entry.context = None
    if entry.stats.status != "restarting":
      entry.stats.status = "stopped"
    self._logger.info("App %s stopped", name)

  async def reload_app(self, name: str, timeout: float | None = None) -> App:  # noqa: ASYNC109
    """Reload an application from its current source and configuration.

    Args:
      name (str): Registered application name.
      timeout (float | None): Maximum seconds to wait for the old instance to release its lock.

    Returns:
      App: The newly initialized application instance.

    Raises:
      KeyError: If ``name`` is not registered.
      Exception: If loading, stopping, or starting the application fails.
    """
    entry = self.apps[name]
    previous_type = entry.app_type
    previous_config = entry.config
    try:
      if entry.file is not None:
        from .loader import _get_app_type_from_file

        entry.app_type = _get_app_type_from_file(entry.file, previous_type.__name__)
      entry.config = await self._app_config(entry.app_type, entry.file)
      await self.stop_app(name, timeout=timeout)
      app = await self.start_app(name, log=False)
    except Exception:  # pylint: disable=broad-exception-caught
      entry.app_type = previous_type
      entry.config = previous_config
      raise
    self._logger.info("App %s reloaded", name)
    if entry.app is not None:
      entry.app.logger.info("Reloaded")
    return app

  async def _invoke(self, function: Callable[[], Any]) -> None:
    """Call a function and await its result when it returns an awaitable.

    Args:
      function (Callable[[], Any]): Zero-argument lifecycle function to invoke.
    """
    result = function()
    if inspect.isawaitable(result):
      await result

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Event listener management
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def add_event_listener(self, app_name: str, event_name: str, callback: Callback) -> int:
    """Register a callback that receives events with the specified name.

    Args:
      app_name (str): Running application that owns the listener.
      event_name (str): Exact event name to match.
      callback (Callback): Function invoked with the application and event payload.

    Returns:
      int: Listener identifier accepted by ``remove_event_listener``.

    Raises:
      RuntimeError: If the application is not registered and running.
    """
    return self._add_listener(app_name, TrigEvent(event_name), callback)

  def remove_event_listener(self, listener_id: int) -> None:
    """Remove one event listener; unknown identifiers are ignored.

    Args:
      listener_id (int): Identifier returned by ``add_event_listener``.
    """
    self._listeners.pop(listener_id, None)
    self._listener_next.pop(listener_id, None)

  def fire_event(self, name: str, data: dict[str, Any] | None = None) -> None:
    """Queue a named event for dispatch on the engine event loop.

    Args:
      name (str): Event name used to select matching listeners.
      data (dict[str, Any] | None): Payload passed to callbacks; ``None`` becomes an empty dictionary.
    """
    if self.stopping:
      return
    self._events.put_nowait(EngineEvent(name, data or {}))

  def _remove_app_listeners(self, app_name: str) -> None:
    """Remove every event listener owned by an application.

    Args:
      app_name (str): Application name whose listeners should be removed.
    """
    for listener_id, listener in tuple(self._listeners.items()):
      if listener[0] == app_name:
        del self._listeners[listener_id]
        self._listener_next.pop(listener_id, None)

  def _add_listener(self, app_name: str, trigger: Trigger, callback: Callback) -> int:
    """Register a trigger callback in the engine listener table.

    Args:
      app_name (str): Running application that owns the listener.
      trigger (Trigger): Event or state trigger used for matching.
      callback (Callback): Function invoked when the trigger matches.

    Returns:
      int: Unique listener identifier.

    Raises:
      RuntimeError: If the application is not registered and running.
    """
    if app_name not in self.apps or self.apps[app_name].app is None:
      raise RuntimeError(f"App '{app_name}' is not running")
    self._next_listener_id += 1
    self._listeners[self._next_listener_id] = (app_name, trigger, callback)
    return self._next_listener_id

  def _interval_elapsed(self, listener_id: int, trigger: Trigger) -> bool:
    """Return whether a matching event passes the ``min_interval`` of a state trigger, and start the next interval when it does.

    Args:
      listener_id (int): Listener whose last accepted event is tracked.
      trigger (Trigger): Trigger of the listener; only ``TrigState`` has a minimum interval.

    Returns:
      bool: ``True`` when the event is accepted, ``False`` when it arrives within the interval and is dropped.
    """
    if not isinstance(trigger, TrigState) or trigger.min_interval <= 0:
      return True
    now = time.monotonic()
    if now < self._listener_next.get(listener_id, 0.0):
      return False
    self._listener_next[listener_id] = now + trigger.min_interval
    return True

  @staticmethod
  def _trigger_matches_event(trigger: Trigger, event: EngineEvent) -> bool:
    """Return whether an event satisfies an event or state trigger.

    Args:
      trigger (Trigger): Trigger definition to evaluate.
      event (EngineEvent): Queued event and payload being tested.

    Returns:
      bool: ``True`` when the trigger matches the event, otherwise ``False``.
    """
    if isinstance(trigger, TrigEvent):
      return trigger.name == event.name
    if isinstance(trigger, TrigState):
      if event.name != "state_changed" or event.data.get("entity") != trigger.entity:
        return False
      wanted = trigger.new
      value = event.data.get("new")
      if wanted is None:
        return True
      if callable(wanted):
        try:
          return wanted(value) is True
        except Exception:  # pylint: disable=broad-exception-caught
          return False
      return wanted == value
    return False

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Application health management
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def add_health_hook(self, key: str, callback: Callable[[Engine, dict[str, Any]], Any]) -> None:
    """Register a callback invoked with each health snapshot.

    Args:
      key (str): Unique hook name; registering it again replaces the previous hook.
      callback (Callable[[Engine, dict[str, Any]], Any]): Synchronous or asynchronous health-report callback.
    """
    self._health_hooks[key] = callback

  def remove_health_hook(self, key: str) -> None:
    """Remove a health snapshot hook; unknown names are ignored.

    Args:
      key (str): Hook name previously passed to ``add_health_hook``.
    """
    self._health_hooks.pop(key, None)

  async def health_command(self, text: str) -> dict[str, Any] | None:
    """Execute a health command addressed to an application.

    Args:
      text (str): Command in ``app_name:action`` form, with ``restart`` or ``snapshot`` as the action.

    Returns:
      dict[str, Any] | None: The requested snapshot for ``snapshot``; ``None`` for restart, invalid, or unknown commands.
    """
    parts = text.strip().split(":", 1)
    if len(parts) != 2:
      return None
    name, action = (part.strip() for part in parts)
    if name not in self.apps:
      self._logger.error("Health command for unknown app: %s", name)
      return None
    if action == "restart":
      await self.reload_app(name)
      return None
    if action == "snapshot":
      return next((row for row in self.health_snapshot()["apps"] if row["name"] == name), None)
    self._logger.error("Unknown health command: %s", action)
    return None

  def heartbeat(self, app: App) -> None:
    """Update the monotonic heartbeat timestamp for a running application.

    Args:
      app (App): Application reporting that it is alive.
    """
    entry = self.apps.get(app.ctx.name)
    if entry is not None:
      entry.stats.ts_heartbeat = asyncio.get_running_loop().time()

  async def check_health(self) -> None:
    """Check configured heartbeat and callback-run timeouts and restart at most one stalled app.

    The first eligible stalled application is reloaded, with exponential throttling after failures or repeated restarts.
    """
    now = asyncio.get_running_loop().time()
    for name, entry in sorted(self.apps.items()):
      if entry.app is None:
        continue
      reason = ""
      if entry.config.heartbeat_timeout > 0 and now - entry.stats.ts_heartbeat > entry.config.heartbeat_timeout:
        reason = "heartbeat_timeout"
      elif entry.config.lastrun_timeout > 0 and now - entry.stats.ts_run > entry.config.lastrun_timeout:
        reason = "lastrun_timeout"
      if not reason:
        entry.stats.status = "running"
        entry.stats.delay = 0.0
        continue
      entry.stats.status = "restart_requested"
      entry.stats.stopinfo = reason
      delay = entry.stats.delay or self._get_supervisor_setting("restart_delay", 120.0)
      if now - entry.stats.ts_restart < delay:
        continue
      entry.stats.status = "restarting"
      try:
        await self.reload_app(name, timeout=self._get_supervisor_setting("restart_lock_timeout", 30.0))
      except Exception as error:  # pylint: disable=broad-exception-caught
        entry.stats.status = "restart_failed"
        entry.stats.stopinfo = "lock_timeout" if isinstance(error, AppLockTimeout) else "restart_failed"
        self._logger.exception("Restart of app %s failed", name)
      finally:
        entry.stats.ts_restart = asyncio.get_running_loop().time()
        entry.stats.restarts += 1
        entry.stats.delay = min(
          delay * self._get_supervisor_setting("restart_throttle", 2.0),
          self._get_supervisor_setting("restart_max", 7200.0),
        )
      break

  def health_snapshot(self, live: bool | None = None) -> dict[str, Any]:
    """Build a health report containing application, callback, and integration-link status.

    Args:
      live (bool | None): Explicit liveness value; ``None`` reports whether the engine is running.

    Returns:
      dict[str, Any]: Snapshot with liveness, interval in minutes, app rows, callback rows, link rows, and app files that failed to load.
    """
    apps = []
    triggers = []
    for name, entry in sorted(self.apps.items()):
      apps.append(entry.stats.get_app_health_snapshot(name))
      for callback, counters in sorted(entry.stats.callbacks.items()):
        row: dict[str, Any] = dict(entry.stats.get_callback_counts(counters))
        row.update({"app": name, "name": callback})
        triggers.append(row)
    interval = self._get_supervisor_setting("scheduler_interval", 60.0)
    return {
      "live": self.running if live is None else live,
      "interval": interval / 60.0,
      "apps": apps,
      "triggers": triggers,
      "links": self.links.get_all_link_health_snapshots(),
      "failed_apps": [{"file": file, "error": error} for file, error in sorted(self.failed_apps.items())],
    }

  async def _health_loop(self) -> None:
    """Periodically check application health, run health hooks, and write supervisor diagnostics.

    The loop exits when engine shutdown begins and always closes its dedicated logger.
    """
    interval = self._get_supervisor_setting("scheduler_interval", 60.0)
    startup_delay = self._get_supervisor_setting("startup_check_delay", 0.0)
    if startup_delay > 0:
      await asyncio.sleep(startup_delay)
    health_logger = build_app_logger(
      self.store,
      AppConfig(
        log_file=str(self.store.logs.get("log_health", "health.log")),
        log_level=str(self.store.logs.get("log_level", "INFO")),
        log_size=None,
        log_generations=None,
      ),
      "health",
    )
    log_interval = max(1, int(self._get_supervisor_setting("log_interval", 10.0)))
    cycle = 0
    try:
      while not self.stopping:
        await asyncio.sleep(interval)
        if self.stopping:
          break
        await self.check_health()
        self._health_live = not self._health_live
        snapshot = self.health_snapshot(live=self._health_live)
        for key, hook in tuple(self._health_hooks.items()):
          try:
            result = hook(self, snapshot)
            if inspect.isawaitable(result):
              await result
          except Exception:  # pylint: disable=broad-exception-caught
            self._logger.exception("Health hook failed: %s", key)
        cycle += 1
        if cycle % log_interval == 0:
          snapshot = self.health_snapshot()
          for row in snapshot["apps"]:
            health_logger.info(
              "App status app=%s status=%s run=%s ok=%s fail=%s restarts=%s",
              row["name"],
              row["status"],
              row["run"],
              row["ok"],
              row["fail"],
              row["restarts"],
            )
        self._rollover_daily_stats()
        self._touch_heartbeat_file()
    finally:
      close_logger(health_logger)

  def _rollover_daily_stats(self) -> None:
    """Reset each application's daily counter baseline when the local calendar day changes."""
    today = dt.datetime.now().date()
    previous = self._stats_day
    if today == previous:
      return
    for entry in self.apps.values():
      entry.stats.daily_base = dict(entry.stats.counters)
    self._stats_day = today

  def _touch_heartbeat_file(self) -> None:
    """Touch the process heartbeat file, creating its parent directory when necessary."""
    heartbeat = self.store.log_dir / "heartbeat"
    try:
      heartbeat.parent.mkdir(parents=True, exist_ok=True)
      heartbeat.touch()
    except OSError:
      self._logger.exception("Unable to update process heartbeat: %s", heartbeat)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Integration link health management
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def link_expect(self, name: str, expect_every: float | None = None) -> None:
    """Mark an integration link as expected to be available.

    Args:
      name (str): Link identifier tracked by the registry.
      expect_every (float | None): Seconds without a success before an ``ok`` link reports ``stale``; ``0`` disables the check, ``None`` keeps it.
    """
    self.links.expect_link(name, expect_every)

  def link_ok(self, name: str, message: str = "") -> None:
    """Record a successful integration link check.

    Args:
      name (str): Link identifier tracked by the registry.
      message (str): Optional diagnostic detail stored with the success state.
    """
    self.links.mark_healthy(name, message)

  def link_fail(self, name: str, message: str = "") -> None:
    """Record that an integration link failed.

    Args:
      name (str): Link identifier tracked by the registry.
      message (str): Optional failure detail exposed in health snapshots.
    """
    self.links.mark_failed(name, message)

  def link_unavailable(self, name: str, message: str = "") -> None:
    """Record that an integration link is unavailable.

    Args:
      name (str): Link identifier tracked by the registry.
      message (str): Optional availability detail exposed in health snapshots.
    """
    self.links.mark_unavailable(name, message)

  def link_reconnect(self, name: str) -> None:
    """Record a link reconnection attempt.

    Args:
      name (str): Link identifier tracked by the registry.
    """
    self.links.increment_reconnects(name)

  def link_retry(self, name: str) -> None:
    """Record a link retry attempt.

    Args:
      name (str): Link identifier tracked by the registry.
    """
    self.links.increment_retries(name)

  def link_event(self, name: str, event: str, message: str = "") -> None:
    """Record one named event of an integration link; the entry point for pipeline steps.

    Args:
      name (str): Link identifier tracked by the registry.
      event (str): One of ``ok``, ``fail``, ``retry`` or ``reconnect``.
      message (str): Optional detail stored with ``ok`` and ``fail``.

    Raises:
      ValueError: If ``event`` is unknown.
    """
    if event == "ok":
      self.links.mark_healthy(name, message)
    elif event == "fail":
      self.links.mark_failed(name, message)
    elif event == "retry":
      self.links.increment_retries(name)
    elif event == "reconnect":
      self.links.increment_reconnects(name)
    else:
      raise ValueError(f"Unknown link event: {event}")

  def link_remove(self, name: str) -> None:
    """Remove a link from health tracking.

    Args:
      name (str): Link identifier to remove.
    """
    self.links.remove_link(name)

  def link_snapshot(self) -> list[dict[str, Any]]:
    """Return the current integration-link health rows.

    Returns:
      list[dict[str, Any]]: Link status dictionaries suitable for a health report.
    """
    return self.links.get_all_link_health_snapshots()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Callback scheduling and execution
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _schedule_callback(self, app_name: str, callback: Callback, data: dict[str, Any]) -> None:
    """Queue a callback unless the per-application pending limit has been reached.

    Args:
      app_name (str): Application whose serialized callback queue receives the work.
      callback (Callback): Function to execute with the application and payload.
      data (dict[str, Any]): Payload passed to the callback.
    """
    limit = int(self.store.config.get("engine", {}).get("max_queued_per_app", 50))
    pending = self._pending_callbacks.get(app_name, 0)
    if limit > 0 and pending >= limit:
      self._logger.warning("App %s has %s queued callbacks, event dropped", app_name, limit)
      return
    self._pending_callbacks[app_name] = pending + 1
    task = asyncio.create_task(self._run_callback(app_name, callback, data))
    self._callback_tasks.add(task)

    def finished(done: asyncio.Task[None]) -> None:
      """Remove a completed callback task and decrement its application's pending count.

      Args:
        done (asyncio.Task[None]): Callback task that finished.
      """
      self._callback_tasks.discard(done)
      current = self._pending_callbacks.get(app_name, 1)
      if current <= 1:
        self._pending_callbacks.pop(app_name, None)
      else:
        self._pending_callbacks[app_name] = current - 1

    task.add_done_callback(finished)

  async def _run_callback(self, app_name: str, callback: Callback, data: dict[str, Any]) -> None:
    """Execute one callback under the owning application's lock and record its outcome.

    Args:
      app_name (str): Application that owns the callback.
      callback (Callback): Synchronous or asynchronous callback to execute.
      data (dict[str, Any]): Payload supplied to the callback.
    """
    entry = self.apps.get(app_name)
    if entry is None or entry.app is None or entry.context is None:
      return
    context = entry.context
    async with context.app_lock:
      if not context.active:
        return
      try:
        if inspect.iscoroutinefunction(callback):
          await callback(entry.app, data)
        else:
          loop = asyncio.get_running_loop()
          await loop.run_in_executor(self._executor, partial(callback, entry.app, data))
        entry.stats.record_callback_result(self._callback_name(callback), StopType.OK)
      except Exception as error:  # pylint: disable=broad-exception-caught
        stop_type = self._callback_stop_type(error)
        entry.stats.record_callback_result(self._callback_name(callback), stop_type)
        logger = context.logger or self._logger
        if stop_type == StopType.ERROR:
          logger.exception("Callback failed")
        elif stop_type == StopType.SOFT:
          logger.info("Callback stopped softly: %s", str(error))
        elif stop_type == StopType.SILENT:
          logger.debug("Callback stopped silently: %s", str(error))

  @staticmethod
  def _callback_name(callback: Callback) -> str:
    """Return the statistics name of a callback, looking through ``functools.partial`` wrappers.

    Args:
      callback (Callback): Plain function, method, or partial object.

    Returns:
      str: Qualified function name, or the callable's type name when it has none.
    """
    while isinstance(callback, partial):
      callback = callback.func
    return getattr(callback, "__qualname__", type(callback).__name__)

  @staticmethod
  def _callback_stop_type(error: Exception) -> StopType:
    """Translate a callback exception's optional stop marker into a ``StopType``.

    Args:
      error (Exception): Exception raised by the callback.

    Returns:
      StopType: Recognized stop type, or ``ERROR`` when no valid marker is present.
    """
    raw_type = getattr(error, "stop_type", None)
    if raw_type is None:
      return StopType.ERROR
    value = getattr(raw_type, "value", raw_type)
    try:
      return StopType(str(value).lower())
    except ValueError:
      return StopType.ERROR

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger creation and cancellation
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _create_trigger(self, app: App, trigger: Trigger, callback: Callback) -> Any:
    """Create and start the engine handle appropriate for a trigger type.

    Args:
      app (App): Application that owns the trigger.
      trigger (Trigger): Event, state, timer, scheduled, or task trigger definition.
      callback (Callback): Function invoked when the trigger fires.

    Returns:
      Any: Listener ID, asyncio task, or task-cancellation pair used as the trigger handle.

    Raises:
      TypeError: If ``trigger`` is not a supported trigger type.
    """
    trigger.on_create(app)
    try:
      return self._start_trigger(app, trigger, callback)
    except Exception:  # pylint: disable=broad-exception-caught
      trigger.on_cancel(app)
      raise

  def _start_trigger(self, app: App, trigger: Trigger, callback: Callback) -> Any:
    """Start the engine handle appropriate for a trigger type.

    Args:
      app (App): Application that owns the trigger.
      trigger (Trigger): Event, state, timer, scheduled, or task trigger definition.
      callback (Callback): Function invoked when the trigger fires.

    Returns:
      Any: Listener ID, asyncio task, or task-cancellation pair used as the trigger handle.

    Raises:
      TypeError: If ``trigger`` is not a supported trigger type.
    """
    if isinstance(trigger, (TrigEvent, TrigState)):
      return self._add_listener(app.ctx.name, trigger, callback)
    if isinstance(trigger, TrigEvery):
      return asyncio.create_task(self._run_repeating(app, trigger, callback))
    if isinstance(trigger, TrigAfter):
      return asyncio.create_task(self._run_once(app, trigger, callback))
    if isinstance(trigger, (TrigAt, TrigDaily)):
      return asyncio.create_task(self._run_scheduled(app, trigger, callback))
    if isinstance(trigger, TrigTask):
      cancel = asyncio.Event()
      return cancel, asyncio.create_task(self._run_task(app, callback, cancel))
    raise TypeError(f"Unsupported trigger: {type(trigger).__name__}")

  def _cancel_trigger(self, app: App, trigger: Trigger, handle: Any) -> None:
    """Cancel or remove one trigger using the handle returned at creation time.

    Args:
      app (App): Application that owns the trigger.
      trigger (Trigger): Trigger definition determining handle cleanup.
      handle (Any): Listener ID, task, or cancellation pair to cancel.

    Raises:
      TypeError: If ``trigger`` is not a supported trigger type.
    """
    try:
      if isinstance(trigger, (TrigEvent, TrigState)):
        self._listeners.pop(handle, None)
        self._listener_next.pop(handle, None)
      elif isinstance(trigger, (TrigEvery, TrigAfter, TrigAt, TrigDaily)):
        handle.cancel()
      elif isinstance(trigger, TrigTask):
        cancel, _ = handle
        cancel.set()
      else:
        raise TypeError(f"Unsupported trigger: {type(trigger).__name__}")
    finally:
      trigger.on_cancel(app)

  async def _run_repeating(self, app: App, trigger: TrigEvery, callback: Callback) -> None:
    """Wait for the initial delay and enqueue a callback at each interval.

    Args:
      app (App): Application whose active state controls the loop.
      trigger (TrigEvery): Delay and repeating interval in seconds.
      callback (Callback): Function enqueued on each tick.
    """
    await asyncio.sleep(trigger.delay)
    while app.ctx.active:
      self._schedule_callback(app.ctx.name, callback, {})
      await asyncio.sleep(trigger.interval)

  async def _run_once(self, app: App, trigger: TrigAfter, callback: Callback) -> None:
    """Wait for a delay and enqueue a callback once if the app remains active.

    Args:
      app (App): Application whose active state controls delivery.
      trigger (TrigAfter): Delay in seconds before delivery.
      callback (Callback): Function enqueued after the delay.
    """
    await asyncio.sleep(trigger.delay)
    if app.ctx.active:
      self._schedule_callback(app.ctx.name, callback, {})

  async def _run_scheduled(self, app: App, trigger: TrigAt | TrigDaily, callback: Callback) -> None:
    """Enqueue a callback at an absolute time or at each daily local-time occurrence.

    Args:
      app (App): Application whose local timezone and active state are used.
      trigger (TrigAt | TrigDaily): Absolute datetime or daily local time schedule.
      callback (Callback): Function enqueued when the schedule is reached.
    """
    while app.ctx.active:
      local_time = app.ctx.store.local_time
      local_zone = local_time.zone
      now = local_time.now()
      if isinstance(trigger, TrigAt):
        target = trigger.when.replace(tzinfo=local_zone) if trigger.when.tzinfo is None else trigger.when.astimezone(local_zone)
        delay = (target - now).total_seconds()
        if delay < 0:
          return
      else:
        candidate = now.replace(hour=trigger.time.hour, minute=trigger.time.minute, second=trigger.time.second, microsecond=trigger.time.microsecond)
        if candidate <= now:
          candidate += dt.timedelta(days=1)
        delay = (candidate - now).total_seconds()
      await asyncio.sleep(max(delay, 0))
      if app.ctx.active:
        self._schedule_callback(app.ctx.name, callback, {})
      if isinstance(trigger, TrigAt):
        return

  async def _run_task(self, app: App, callback: Callback, cancel: asyncio.Event) -> None:
    """Run a long-lived task callback with an event it can observe for cancellation.

    Args:
      app (App): Application receiving the task callback.
      callback (Callback): Function invoked with a ``cancel`` event payload.
      cancel (asyncio.Event): Event set when the task trigger is cancelled.
    """
    data: dict[str, Any] = {"cancel": cancel}
    try:
      await self._invoke_callback(app, callback, data)
    except asyncio.CancelledError:
      return

  async def _invoke_callback(self, app: App, callback: Callback, data: dict[str, Any]) -> None:
    """Invoke a callback asynchronously or in the shared executor when it is synchronous.

    Args:
      app (App): Application passed as the callback's first argument.
      callback (Callback): Synchronous or asynchronous callback to run.
      data (dict[str, Any]): Payload passed as the callback's second argument.
    """
    if inspect.iscoroutinefunction(callback):
      await callback(app, data)
    else:
      await asyncio.get_running_loop().run_in_executor(self._executor, partial(callback, app, data))
