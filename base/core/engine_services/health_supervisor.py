"""Health supervisor: check the health of the applications of an engine, restart stalled ones and report the state.

Public API:

  - ``HealthSupervisor(runtime, reload_app, owner)``: the supervisor of one engine:

    - ``start()``, ``stop()``: start the supervisor task, and cancel it and wait for it; ``stop`` is idempotent
    - ``check()``: restart at most one stalled app
    - ``snapshot(live=None)``: apps, callback counters (``triggers``), ``links`` and ``failed_apps``
    - ``command("app:restart")`` and ``command("app:snapshot")``
    - ``add_hook(key, callback)``, ``remove_hook(key)``: callbacks that receive each snapshot, synchronous or asynchronous

Settings:

  - ``engine.supervisor`` holds the numbers below:

    - ``scheduler_interval``: seconds between health cycles (default 60)
    - ``startup_check_delay``: seconds before the first health cycle (default 0)
    - ``log_interval``: health cycles between the status lines in the health log (default 10)
    - ``restart_delay``: seconds before a stalled app is restarted again (default 120)
    - ``restart_lock_timeout``: seconds a restart waits for the app lock (default 30)
    - ``restart_throttle``: factor applied to the restart delay after each restart (default 2)
    - ``restart_max``: upper bound of the restart delay in seconds (default 7200)
  - ``logs.log_health`` and ``logs.log_level``: file and level of the health log (defaults ``health.log`` and ``INFO``).
  - The ``AppConfig`` of an app holds ``heartbeat_timeout`` and ``lastrun_timeout``.

Behavior:

  - The supervisor reloads a stalled app. The restart delay grows by ``restart_throttle`` up to ``restart_max`` and resets when the app is healthy.
    A restart that fails sets the status ``restart_failed``.
  - A hook exception is logged and does not stop the supervisor. Each cycle touches ``heartbeat`` in the log directory.
    The daily counter baseline is reset when the local day changes.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import datetime as dt
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

# OWN MODULES
from ..app import App, AppConfig
from ..health import AppLockTimeout
from ..log_setup import build_app_logger, close_logger
from .runtime import Runtime

ReloadApp = Callable[..., Awaitable[App]]
HealthHook = Callable[[Any, dict[str, Any]], Any]


# =============================================================================
# CLASSES
# =============================================================================
class HealthSupervisor:
  """Check the health of the applications of an engine, restart stalled ones and report the state.

  Attributes:
    runtime (Runtime): Shared engine state.
    live (bool): Flag toggled on every health cycle so consumers can see that the supervisor is alive.
    _reload_app (ReloadApp): Internal. Coroutine function ``reload_app(name, timeout=None)`` of the engine.
    _owner (Any): Internal. First argument of the hooks; the engine.
    _task (asyncio.Task[None] | None): Internal. Supervisor task; None when not running.
    _hooks (dict[str, HealthHook]): Internal. Callbacks by key that receive each health snapshot.
    _stats_day (dt.date): Internal. Local calendar day used as the baseline for daily statistics.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, runtime: Runtime, reload_app: ReloadApp, owner: Any) -> None:
    """Create the supervisor of one engine.

    Args:
      runtime: Shared engine state.
      reload_app: Coroutine function that reloads an app, with the engine's ``reload_app`` signature.
      owner: Object passed as the first argument to the health hooks.
    """
    self.runtime = runtime
    self.live = False
    self._reload_app = reload_app
    self._owner = owner
    self._task: asyncio.Task[None] | None = None
    self._hooks: dict[str, HealthHook] = {}
    self._stats_day = dt.datetime.now().date()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def start(self) -> None:
    """Start the supervisor task."""
    self._task = asyncio.create_task(self._loop())

  async def stop(self) -> None:
    """Cancel the supervisor task and wait for it; calling it again does nothing."""
    if self._task is not None:
      self._task.cancel()
      await asyncio.gather(self._task, return_exceptions=True)
      self._task = None

  def add_hook(self, key: str, callback: HealthHook) -> None:
    """Register a callback invoked with each health snapshot.

    Args:
      key: Unique hook name; registering it again replaces the previous hook.
      callback: Synchronous or asynchronous callback that receives the engine and the snapshot.
    """
    self._hooks[key] = callback

  def remove_hook(self, key: str) -> None:
    """Remove a health snapshot hook; unknown names are ignored.

    Args:
      key: Hook name previously passed to ``add_hook``.
    """
    self._hooks.pop(key, None)

  async def command(self, text: str) -> dict[str, Any] | None:
    """Execute a health command addressed to an application.

    Args:
      text: Command in ``app_name:action`` form, with ``restart`` or ``snapshot`` as the action.

    Returns:
      dict[str, Any] | None: The requested snapshot for ``snapshot``; ``None`` for restart, invalid, or unknown commands.
    """
    runtime = self.runtime
    parts = text.strip().split(":", 1)
    if len(parts) != 2:
      runtime.logger.error("Malformed health command, expected app_name:action: %r", text)
      return None
    name, action = (part.strip() for part in parts)
    if name not in runtime.apps:
      runtime.logger.error("Health command for unknown app: %s", name)
      return None
    if action == "restart":
      await self._reload_app(name)
      return None
    if action == "snapshot":
      return next((row for row in self.snapshot()["apps"] if row["name"] == name), None)
    runtime.logger.error("Unknown health command: %s", action)
    return None

  async def check(self) -> None:
    """Check configured heartbeat and callback-run timeouts and restart at most one stalled app.

    The first eligible stalled application is reloaded, with exponential throttling after failures or repeated restarts.
    """
    runtime = self.runtime
    now = asyncio.get_running_loop().time()
    for name, entry in sorted(runtime.apps.items()):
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
      delay = entry.stats.delay or runtime.settings.supervisor("restart_delay", 120.0)
      if now - entry.stats.ts_restart < delay:
        continue
      entry.stats.status = "restarting"
      try:
        await self._reload_app(name, timeout=runtime.settings.supervisor("restart_lock_timeout", 30.0))
      except Exception as error:  # pylint: disable=broad-exception-caught
        entry.stats.status = "restart_failed"
        entry.stats.stopinfo = "lock_timeout" if isinstance(error, AppLockTimeout) else "restart_failed"
        runtime.logger.exception("Restart of app %s failed", name)
      finally:
        entry.stats.ts_restart = asyncio.get_running_loop().time()
        entry.stats.restarts += 1
        entry.stats.delay = min(
          delay * runtime.settings.supervisor("restart_throttle", 2.0),
          runtime.settings.supervisor("restart_max", 7200.0),
        )
      break

  def snapshot(self, live: bool | None = None) -> dict[str, Any]:
    """Build a health report containing application, callback, and integration-link status.

    Args:
      live: Explicit liveness value; ``None`` reports whether the engine is running.

    Returns:
      dict[str, Any]: Snapshot with liveness, interval in minutes, app rows, callback rows, link rows, and app files that failed to load.
    """
    runtime = self.runtime
    apps = []
    triggers = []
    for name, entry in sorted(runtime.apps.items()):
      apps.append(entry.stats.get_app_health_snapshot(name))
      for callback, counters in sorted(entry.stats.callbacks.items()):
        row: dict[str, Any] = dict(entry.stats.get_callback_counts(counters))
        row.update({"app": name, "name": callback})
        triggers.append(row)
    interval = runtime.settings.supervisor("scheduler_interval", 60.0)
    return {
      "live": runtime.running if live is None else live,
      "interval": interval / 60.0,
      "apps": apps,
      "triggers": triggers,
      "links": runtime.links.get_all_link_health_snapshots(),
      "failed_apps": [{"file": file, "error": error} for file, error in sorted(runtime.failed_apps.items())],
    }

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _loop(self) -> None:
    """Periodically check application health, run health hooks, and write supervisor diagnostics.

    The loop exits when engine shutdown begins and always closes its dedicated logger.
    """
    runtime = self.runtime
    interval = runtime.settings.supervisor("scheduler_interval", 60.0)
    startup_delay = runtime.settings.supervisor("startup_check_delay", 0.0)
    if startup_delay > 0:
      await asyncio.sleep(startup_delay)
    health_logger = build_app_logger(
      runtime.store,
      AppConfig(
        log_file=str(runtime.store.logs.get("log_health", "health.log")),
        log_size=None,
        log_generations=None,
      ),
      "health",
    )
    log_interval = max(1, int(runtime.settings.supervisor("log_interval", 10.0)))
    cycle = 0
    try:
      while not runtime.stopping:
        await asyncio.sleep(interval)
        if runtime.stopping:
          break
        try:
          await self.check()
        except Exception:  # pylint: disable=broad-exception-caught
          runtime.logger.exception("Health check failed; the supervisor keeps running")
        self.live = not self.live
        snapshot = self.snapshot(live=self.live)
        for key, hook in tuple(self._hooks.items()):
          try:
            result = hook(self._owner, snapshot)
            if inspect.isawaitable(result):
              await result
          except Exception:  # pylint: disable=broad-exception-caught
            runtime.logger.exception("Health hook failed: %s", key)
        cycle += 1
        if cycle % log_interval == 0:
          snapshot = self.snapshot()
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
    if today == self._stats_day:
      return
    for entry in self.runtime.apps.values():
      entry.stats.daily_base = dict(entry.stats.counters)
    self._stats_day = today

  def _touch_heartbeat_file(self) -> None:
    """Touch the process heartbeat file, creating its parent directory when necessary."""
    heartbeat = self.runtime.store.log_dir / "heartbeat"
    try:
      heartbeat.parent.mkdir(parents=True, exist_ok=True)
      heartbeat.touch()
    except OSError:
      self.runtime.logger.exception("Unable to update process heartbeat: %s", heartbeat)
