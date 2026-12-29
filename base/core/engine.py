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
  - Triggers: ``schedule_callback(app_name, callback, data)``, ``create_trigger(app, trigger, callback)`` and ``cancel_trigger(app, trigger, handle)``
    delegate to the ``Dispatcher``.
  - ``runtime`` and ``bus``: the shared state and the event bus, see ``engine_services/runtime.py`` and ``engine_services/event_bus.py``.
  - Health:

    - ``health_snapshot(live=None)``: apps, callback counters (``triggers``), ``links`` and ``failed_apps``
    - ``health_command("app:restart")`` and ``health_command("app:snapshot")``
    - ``add_health_hook(key, callback)``, ``remove_health_hook(key)``: callbacks that receive each snapshot, synchronous or asynchronous
    - ``check_health()``: restart at most one stalled app
    - ``heartbeat(app)``: record that an app is alive
  - Links:

    - ``link``: a ``LinkReporter`` with ``expect``, ``ok``, ``fail``, ``unavailable``, ``reconnect``, ``retry``, ``remove``, ``snapshot`` and
      ``event(name, event, message="")`` (``ok``, ``fail``, ``retry`` or ``reconnect``, for pipeline steps)
    - ``link_expect``, ``link_ok``, ``link_fail``, ``link_unavailable``, ``link_reconnect``, ``link_retry``, ``link_remove``, ``link_snapshot`` and
      ``link_event``: the same calls on the engine itself, kept for compatibility
  - ``integrations``: started integrations by name, copied into the state of each app at start.
  - ``failed_apps``: error text by app file that failed to load.
  - ``app_levels``: log level by resolved app file, from runtime.yaml.
  - ``integration_logger(name)``: the log ``integrations/<name>.log``.

Settings:

  - ``engine.max_queued_per_app``: see ``engine_services/dispatcher.py``.
  - ``engine.slow_callback_ms``: see ``engine_services/dispatcher.py``.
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
  - Callback queueing, serialization, exception handling and triggers are done by ``engine_services/dispatcher.py``. The health and reload
    supervisors are in ``engine_services/health_supervisor.py`` and ``engine_services/reload_supervisor.py``.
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
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

# OWN MODULES
from .app import App, AppConfig, AppContext
from .config_file import app_yaml_path, load_yaml, merge_settings
from .engine_services.dispatcher import Dispatcher
from .engine_services.event_bus import EngineEvent, EventBus
from .engine_services.health_supervisor import HealthSupervisor
from .engine_services.reload_supervisor import ReloadSupervisor
from .engine_services.runtime import AppEntry, Runtime
from .entities import Entities
from .health import AppLockTimeout, LinkReporter
from .logging import build_app_logger, close_logger, integration_logger
from .project_store import ProjectStore, SecretError, resolve_secrets
from .triggers import Callback, TrigEvent, Trigger

# =============================================================================
# GLOBALS
# =============================================================================
__all__ = ["AppEntry", "Engine", "EngineEvent"]


# =============================================================================
# Engine class for managing application lifecycle and event dispatch
# =============================================================================
class Engine:
  """Coordinate application instances, triggers, events, and runtime supervision.

  The engine owns one event loop, dispatches blocking callbacks through a shared executor, and keeps callbacks from the same application serialized.

  Attributes:
    runtime (Runtime): State shared with the services of the engine.
    bus (EventBus): Event queue and listener table.
    store (ProjectStore): Project configuration and paths.
    apps (dict[str, AppEntry]): Registered applications by name, including their instance, context and statistics.
    failed_apps (dict[str, str]): Error text by app file that failed to load.
    integrations (dict[str, Any]): Started integrations by name, shared with applications through their context.
    links (LinkRegistry): Health registry of external links (connections and message streams) reported by integrations.
    running (bool): True while the engine event loop is processing events.
    stopping (bool): True once shutdown has begun; background loops exit and new work is refused.
    app_levels (dict[Path, str]): Log level by resolved app file, from runtime.yaml.
    _events (asyncio.Queue[EngineEvent | None]): Internal. Queue of the bus; None signals the dispatcher to stop.
    _dispatcher (Dispatcher): Internal. Creates the triggers and runs the callbacks serialized per application.
    _health (HealthSupervisor): Internal. Supervisor that checks the health of the apps and reports it.
    _reload (ReloadSupervisor): Internal. Supervisor that reloads the apps and runtime.yaml when their files change.
    _logger (logging.Logger): Internal. Engine logger, "hassapps.engine".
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
    self.runtime = Runtime(store or ProjectStore.default("."))
    self.store = self.runtime.store
    self.apps = self.runtime.apps
    self.failed_apps = self.runtime.failed_apps
    self.integrations = self.runtime.integrations
    self.links = self.runtime.links
    self.link = LinkReporter(self.links)
    self._logger = self.runtime.logger
    self.bus = EventBus(self.runtime)
    self._events = self.bus.events
    self._dispatcher = Dispatcher(self.runtime, self.bus, worker_count)
    self._health = HealthSupervisor(self.runtime, self.reload_app, self)
    self._reload = ReloadSupervisor(self.runtime, self.reload_app, self.stop_app, self._load_app_files)

  @property
  def running(self) -> bool:
    """bool: True while the engine event loop is processing events."""
    return self.runtime.running

  @running.setter
  def running(self, value: bool) -> None:
    self.runtime.running = value

  @property
  def stopping(self) -> bool:
    """bool: True once shutdown has begun."""
    return self.runtime.stopping

  @stopping.setter
  def stopping(self, value: bool) -> None:
    self.runtime.stopping = value

  @property
  def app_levels(self) -> dict[Path, str]:
    """dict[Path, str]: Log level by resolved app file, from runtime.yaml."""
    return self.runtime.app_levels

  @app_levels.setter
  def app_levels(self, value: dict[Path, str]) -> None:
    self.runtime.app_levels = value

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
    self._reload.start()
    self._health.start()
    try:
      while True:
        event = await self.bus.next_event()
        if event is None:
          break
        if event.name == "app_control":
          await self._on_app_control(event.data)
          continue
        for app_name, callback in self.bus.matching(event):
          self._dispatcher.schedule(app_name, callback, event.data)
    finally:
      self.running = False
      await self._health.stop()
      await self._reload.stop()

  async def stop_engine(self) -> None:
    """Stop applications and integrations, cancel supervisors, and drain callback tasks.

    The operation is idempotent and wakes ``run_engine`` by enqueueing its shutdown sentinel.
    """
    if self.stopping:
      return
    self.stopping = True
    await self._health.stop()
    await self._reload.stop()
    deadline = asyncio.get_running_loop().time() + self.runtime.settings.supervisor("shutdown_timeout", 8.0)
    await self._within("callbacks", self._dispatcher.shutdown_callbacks(self.runtime.settings.supervisor("shutdown_grace", 5.0)), deadline)
    for name in tuple(self.apps):
      await self._within(f"app {name}", self.stop_app(name), deadline)
    for integration_name, integration in tuple(self.integrations.items()):
      stop = getattr(integration, "stop", None)
      if stop is not None:
        await self._within(f"integration {integration_name}", self._call_stop(stop), deadline)
    self.integrations.clear()
    self.bus.stop()
    await self._within("callback tasks", self._dispatcher.drain(), deadline)
    self._dispatcher.close()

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

  async def _load_app_files(self, app_dir: str | Path, files: list[str]) -> list[App]:
    """Load and register app files; the loader is imported here because it imports the engine.

    Args:
      app_dir (str | Path): Directory that holds the app files.
      files (list[str]): App files relative to ``app_dir``.

    Returns:
      list[App]: The apps that loaded.
    """
    from .engine_services.file_loader import load_app_files

    return await load_app_files(self, app_dir, files)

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
    state: dict[str, Any] = {**self.integrations, "link": self.link.event}
    state["entities"] = Entities(state)  # over the app state, so a backend added to it is found too
    context = AppContext(
      name,
      self,
      entry.config,
      self.store,
      state=state,
      logger=build_app_logger(self.store, replace(entry.config, log_level=self.runtime.app_level(entry)), name),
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
      entry.app.delete_all_handles()
      entry.app.logger.info("Stopped")
    finally:
      context.app_lock.release()
      close_logger(context.logger)
    self.bus.remove_app_listeners(name)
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
        from .engine_services.file_loader import _get_app_type_from_file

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
    return self.bus.add_listener(app_name, TrigEvent(event_name), callback)

  def remove_event_listener(self, listener_id: int) -> None:
    """Remove one event listener; unknown identifiers are ignored.

    Args:
      listener_id (int): Identifier returned by ``add_event_listener``.
    """
    self.bus.remove_listener(listener_id)

  def fire_event(self, name: str, data: dict[str, Any] | None = None) -> None:
    """Queue a named event for dispatch on the engine event loop.

    Args:
      name (str): Event name used to select matching listeners.
      data (dict[str, Any] | None): Payload passed to callbacks; ``None`` becomes an empty dictionary.
    """
    self.bus.fire(name, data)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Application health management
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def add_health_hook(self, key: str, callback: Callable[[Engine, dict[str, Any]], Any]) -> None:
    """Register a callback invoked with each health snapshot.

    Args:
      key (str): Unique hook name; registering it again replaces the previous hook.
      callback (Callable[[Engine, dict[str, Any]], Any]): Synchronous or asynchronous health-report callback.
    """
    self._health.add_hook(key, callback)

  def remove_health_hook(self, key: str) -> None:
    """Remove a health snapshot hook; unknown names are ignored.

    Args:
      key (str): Hook name previously passed to ``add_health_hook``.
    """
    self._health.remove_hook(key)

  async def health_command(self, text: str) -> dict[str, Any] | None:
    """Execute a health command addressed to an application.

    Args:
      text (str): Command in ``app_name:action`` form, with ``restart`` or ``snapshot`` as the action.

    Returns:
      dict[str, Any] | None: The requested snapshot for ``snapshot``; ``None`` for restart, invalid, or unknown commands.
    """
    return await self._health.command(text)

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
    await self._health.check()

  def health_snapshot(self, live: bool | None = None) -> dict[str, Any]:
    """Build a health report containing application, callback, and integration-link status.

    Args:
      live (bool | None): Explicit liveness value; ``None`` reports whether the engine is running.

    Returns:
      dict[str, Any]: Snapshot with liveness, interval in minutes, app rows, callback rows, link rows, and app files that failed to load.
    """
    return self._health.snapshot(live)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Integration link health management
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def link_expect(self, name: str, expect_every: float | None = None) -> None:
    """Mark a link as expected; same as ``link.expect``."""
    self.link.expect(name, expect_every)

  def link_ok(self, name: str, message: str = "") -> None:
    """Record a successful link check; same as ``link.ok``."""
    self.link.ok(name, message)

  def link_fail(self, name: str, message: str = "") -> None:
    """Record a link failure; same as ``link.fail``."""
    self.link.fail(name, message)

  def link_unavailable(self, name: str, message: str = "") -> None:
    """Record an unavailable link; same as ``link.unavailable``."""
    self.link.unavailable(name, message)

  def link_reconnect(self, name: str) -> None:
    """Record a reconnection attempt; same as ``link.reconnect``."""
    self.link.reconnect(name)

  def link_retry(self, name: str) -> None:
    """Record a retry attempt; same as ``link.retry``."""
    self.link.retry(name)

  def link_event(self, name: str, event: str, message: str = "") -> None:
    """Record one named link event; same as ``link.event``."""
    self.link.event(name, event, message)

  def link_remove(self, name: str) -> None:
    """Remove a link from health tracking; same as ``link.remove``."""
    self.link.remove(name)

  def link_snapshot(self) -> list[dict[str, Any]]:
    """Return the link health rows; same as ``link.snapshot``."""
    return self.link.snapshot()
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Callback scheduling and triggers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def schedule_callback(self, app_name: str, callback: Callback, data: dict[str, Any]) -> None:
    """Queue a callback unless the per-application pending limit has been reached.

    Args:
      app_name (str): Application whose serialized callback queue receives the work.
      callback (Callback): Function to execute with the application and payload.
      data (dict[str, Any]): Payload passed to the callback.
    """
    self._dispatcher.schedule(app_name, callback, data)

  def create_trigger(self, app: App, trigger: Trigger, callback: Callback) -> Any:
    """Create and start the handle appropriate for a trigger type.

    Args:
      app (App): Application that owns the trigger.
      trigger (Trigger): Event, state, timer, scheduled, or task trigger definition.
      callback (Callback): Function invoked when the trigger fires.

    Returns:
      Any: Listener ID, asyncio task, or task-cancellation pair used as the trigger handle.

    Raises:
      TypeError: If ``trigger`` is not a supported trigger type.
    """
    return self._dispatcher.create_trigger(app, trigger, callback)

  def cancel_trigger(self, app: App, trigger: Trigger, handle: Any) -> None:
    """Cancel or remove one trigger using the handle returned at creation time.

    Args:
      app (App): Application that owns the trigger.
      trigger (Trigger): Trigger definition determining handle cleanup.
      handle (Any): Listener ID, task, or cancellation pair to cancel.

    Raises:
      TypeError: If ``trigger`` is not a supported trigger type.
    """
    self._dispatcher.cancel_trigger(app, trigger, handle)
