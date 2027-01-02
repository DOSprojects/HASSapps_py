"""Dispatcher: create the triggers of the applications and run their callbacks one at a time per application.

Public API:

  - ``Dispatcher(runtime, bus, worker_count=8)``: the callback and trigger machinery of one engine:

    - ``schedule(app_name, callback, data)``: queue a callback for an application; drop it when the queue limit is reached
    - ``create_trigger(app, trigger, callback)``: start a trigger and return its handle
    - ``cancel_trigger(app, trigger, handle)``: stop a trigger with the handle that ``create_trigger`` returned
    - ``shutdown_callbacks(grace)``: let active callbacks finish, discard queued ones, then cancel the rest
    - ``drain()``: wait until every callback task is done
    - ``close()``: stop the thread pool

Settings:

  - ``engine.max_queued_per_app``: queued plus running callbacks allowed per app (default 50; 0 or less means no limit).
  - ``engine.slow_callback_ms``: a callback that runs at least this long is logged as ``status=slow`` (default 0: off).

Behavior:

  - Callbacks of one app never overlap: each holds ``app_lock`` for the whole call, also while it awaits. Other apps continue.
  - Synchronous callbacks run in the bounded thread pool of the dispatcher, asynchronous ones as loop tasks.
  - A callback queued for an app that has stopped is discarded. When the queue limit is reached the event is dropped and a ``status=dropped`` warning is logged.
  - A callback exception is logged with the app logger. It is counted as ``error``, unless it has a ``stop_type`` of ``soft``, ``silent`` or ``spawn``.
    ``soft`` is logged as info and ``silent`` as debug.
  - Each callback writes one ``key=value`` line to the callback logger (the runtime log):
    ``callback app=<app> cb=<name> status=<ok|slow|failed|soft|silent|spawn|dropped> ms=<n>``, plus ``queued=<n> wait=<ms>`` when the app has more
    than one callback queued, and ``error=<text>`` on a failure. A value with a space is double-quoted.
    ``failed``, ``slow`` and ``dropped`` are warnings and are written at the default level; the others are DEBUG lines.
  - Timers and scheduled triggers enqueue their callback through the same queue and stop when the app is no longer active.
    A ``TrigTask`` receives a ``cancel`` event in its payload that is set when the trigger is cancelled.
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
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any

# OWN MODULES
from ..app import App
from ..health import StopType
from ..triggers import Callback, TrigAfter, TrigAt, TrigDaily, TrigEvent, TrigEvery, Trigger, TrigState, TrigTask
from ..utils import log_value
from ..utils_time import now_monotonic
from .event_bus import EventBus
from .runtime import Runtime


# =============================================================================
# CLASSES
# =============================================================================
class Dispatcher:
  """Start triggers and run their callbacks serialized per application.

  Attributes:
    runtime (Runtime): Shared engine state.
    bus (EventBus): Event bus that holds the listeners of event and state triggers.
    _executor (ThreadPoolExecutor): Internal. Shared thread pool that runs synchronous callbacks.
    _tasks (set[asyncio.Task[None]]): Internal. Callback tasks currently running.
    _pending (dict[str, int]): Internal. Queued or running callbacks per application.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, runtime: Runtime, bus: EventBus, worker_count: int = 8) -> None:
    """Create the dispatcher of one engine.

    Args:
      runtime: Shared engine state.
      bus: Event bus that holds the listeners.
      worker_count: Maximum number of worker threads for synchronous callbacks.
    """
    self.runtime = runtime
    self.bus = bus
    self._executor = ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="hassapps")
    self._tasks: set[asyncio.Task[None]] = set()
    self._pending: dict[str, int] = {}

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def schedule(self, app_name: str, callback: Callback, data: dict[str, Any]) -> None:
    """Queue a callback unless the per-application pending limit has been reached.

    Args:
      app_name: Application whose serialized callback queue receives the work.
      callback: Function to execute with the application and payload.
      data: Payload passed to the callback.
    """
    runtime = self.runtime
    limit = runtime.settings.max_queued_per_app()
    pending = self._pending.get(app_name, 0)
    if limit > 0 and pending >= limit:
      runtime.run_logger.warning(
        "callback app=%s cb=%s status=dropped queued=%d limit=%d", app_name, self._callback_label(app_name, callback), pending, limit
      )
      return
    self._pending[app_name] = pending + 1
    task = asyncio.create_task(self._run_callback(app_name, callback, data, pending + 1, now_monotonic()))
    self._tasks.add(task)

    def finished(done: asyncio.Task[None]) -> None:
      """Remove a completed callback task and decrement its application's pending count.

      Args:
        done: Callback task that finished.
      """
      self._tasks.discard(done)
      current = self._pending.get(app_name, 1)
      if current <= 1:
        self._pending.pop(app_name, None)
      else:
        self._pending[app_name] = current - 1

    task.add_done_callback(finished)

  async def shutdown_callbacks(self, grace: float) -> None:
    """Let active callbacks finish for ``grace`` seconds, discard queued ones, then cancel the rest.

    Args:
      grace: Seconds active callbacks may keep running during shutdown.
    """
    for entry in self.runtime.apps.values():
      if entry.context is not None:
        entry.context.active = False
    tasks = tuple(self._tasks)
    if not tasks:
      return
    _, pending = await asyncio.wait(tasks, timeout=grace)
    for task in pending:
      task.cancel()
    if pending:
      self.runtime.logger.warning("Shutdown cancelled %s callback(s) still running after %s s", len(pending), grace)
      await asyncio.gather(*pending, return_exceptions=True)

  async def drain(self) -> None:
    """Wait until every callback task is done; the tasks' own errors are ignored."""
    if self._tasks:
      await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

  def close(self) -> None:
    """Stop the thread pool without waiting for running workers."""
    self._executor.shutdown(wait=False, cancel_futures=True)

  def create_trigger(self, app: App, trigger: Trigger, callback: Callback) -> Any:
    """Create and start the engine handle appropriate for a trigger type.

    Args:
      app: Application that owns the trigger.
      trigger: Event, state, timer, scheduled, or task trigger definition.
      callback: Function invoked when the trigger fires.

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

  def cancel_trigger(self, app: App, trigger: Trigger, handle: Any) -> None:
    """Cancel or remove one trigger using the handle returned at creation time.

    Args:
      app: Application that owns the trigger.
      trigger: Trigger definition determining handle cleanup.
      handle: Listener ID, task, or cancellation pair to cancel.

    Raises:
      TypeError: If ``trigger`` is not a supported trigger type.
    """
    try:
      if isinstance(trigger, (TrigEvent, TrigState)):
        self.bus.remove_listener(handle)
      elif isinstance(trigger, (TrigEvery, TrigAfter, TrigAt, TrigDaily)):
        handle.cancel()
      elif isinstance(trigger, TrigTask):
        cancel, _ = handle
        cancel.set()
      else:
        raise TypeError(f"Unsupported trigger: {type(trigger).__name__}")
    finally:
      trigger.on_cancel(app)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _run_callback(self, app_name: str, callback: Callback, data: dict[str, Any], queued: int = 1, scheduled: float | None = None) -> None:
    """Execute one callback under the owning application's lock and record its outcome.

    Args:
      app_name: Application that owns the callback.
      callback: Synchronous or asynchronous callback to execute.
      data: Payload supplied to the callback.
      queued: Number of callbacks of the app that were queued or running when this one was scheduled.
      scheduled: Monotonic time of scheduling; with ``queued`` above 1 the trace shows the wait for the app lock.
    """
    runtime = self.runtime
    entry = runtime.apps.get(app_name)
    if entry is None or entry.app is None or entry.context is None:
      return
    context = entry.context
    async with context.app_lock:
      if not context.active:
        return
      started = now_monotonic()
      name = self._callback_label(app_name, callback)
      backlog = f" queued={queued} wait={(started - scheduled) * 1000:.0f}" if queued > 1 and scheduled is not None else ""
      try:
        if inspect.iscoroutinefunction(callback):
          await callback(entry.app, data)
        else:
          loop = asyncio.get_running_loop()
          await loop.run_in_executor(self._executor, partial(callback, entry.app, data))
        entry.stats.record_callback_result(self._callback_name(callback), StopType.OK)
        elapsed = (now_monotonic() - started) * 1000
        slow = runtime.settings.slow_callback_ms()
        is_slow = slow > 0 and elapsed >= slow
        runtime.run_logger.log(
          logging.WARNING if is_slow else logging.DEBUG, "callback app=%s cb=%s status=%s ms=%.0f%s", app_name, name, "slow" if is_slow else "ok", elapsed, backlog
        )
      except Exception as error:  # pylint: disable=broad-exception-caught
        stop_type = self._callback_stop_type(error)
        runtime.run_logger.log(
          logging.WARNING if stop_type == StopType.ERROR else logging.DEBUG,
          "callback app=%s cb=%s status=%s ms=%.0f%s error=%s",
          app_name, name, "failed" if stop_type == StopType.ERROR else stop_type.value, (now_monotonic() - started) * 1000, backlog,
          log_value(f"{type(error).__name__}: {error}" if str(error) else type(error).__name__),
        )
        entry.stats.record_callback_result(self._callback_name(callback), stop_type)
        logger = context.logger or runtime.logger
        if stop_type == StopType.ERROR:
          logger.exception("Callback failed")
        elif stop_type == StopType.SOFT:
          logger.info("Callback stopped softly: %s", str(error))
        elif stop_type == StopType.SILENT:
          logger.debug("Callback stopped silently: %s", str(error))

  @staticmethod
  def _callback_label(app_name: str, callback: Callback) -> str:
    """Return the short callback name for the trace: the qualified name without the app class prefix and without ``<locals>``.

    Args:
      app_name: Application that owns the callback.
      callback: Plain function, method, or partial object.

    Returns:
      str: For example ``on_stats``, or ``_state_callback.callback`` for a nested function.
    """
    parts = [part for part in Dispatcher._callback_name(callback).split(".") if part != "<locals>"]
    if len(parts) > 1 and parts[0] == app_name:
      parts = parts[1:]
    return ".".join(parts)

  @staticmethod
  def _callback_name(callback: Callback) -> str:
    """Return the statistics name of a callback, looking through ``functools.partial`` wrappers.

    Args:
      callback: Plain function, method, or partial object.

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
      error: Exception raised by the callback.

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

  def _start_trigger(self, app: App, trigger: Trigger, callback: Callback) -> Any:
    """Start the engine handle appropriate for a trigger type.

    Args:
      app: Application that owns the trigger.
      trigger: Event, state, timer, scheduled, or task trigger definition.
      callback: Function invoked when the trigger fires.

    Returns:
      Any: Listener ID, asyncio task, or task-cancellation pair used as the trigger handle.

    Raises:
      TypeError: If ``trigger`` is not a supported trigger type.
    """
    if isinstance(trigger, (TrigEvent, TrigState)):
      return self.bus.add_listener(app.ctx.name, trigger, callback)
    if isinstance(trigger, TrigEvery):
      return self._watch(asyncio.create_task(self._run_repeating(app, trigger, callback)), app)
    if isinstance(trigger, TrigAfter):
      return self._watch(asyncio.create_task(self._run_once(app, trigger, callback)), app)
    if isinstance(trigger, (TrigAt, TrigDaily)):
      return self._watch(asyncio.create_task(self._run_scheduled(app, trigger, callback)), app)
    if isinstance(trigger, TrigTask):
      cancel = asyncio.Event()
      return cancel, asyncio.create_task(self._run_task(app, callback, cancel))
    raise TypeError(f"Unsupported trigger: {type(trigger).__name__}")

  def _watch(self, task: asyncio.Task[None], app: App) -> asyncio.Task[None]:
    """Log an exception that ends a timer task, so the timer does not stop without a trace.

    Args:
      task: Timer task of one trigger.
      app: Application that owns the trigger.

    Returns:
      asyncio.Task[None]: The same task.
    """

    def done(finished: asyncio.Task[None]) -> None:
      """Log the exception of a finished timer task."""
      if not finished.cancelled() and (error := finished.exception()) is not None:
        self.runtime.logger.error("Timer of app %s stopped: %s: %s", app.ctx.name, type(error).__name__, error, exc_info=error)

    task.add_done_callback(done)
    return task

  async def _run_repeating(self, app: App, trigger: TrigEvery, callback: Callback) -> None:
    """Wait for the initial delay and enqueue a callback at each interval.

    Args:
      app: Application whose active state controls the loop.
      trigger: Delay and repeating interval in seconds.
      callback: Function enqueued on each tick.
    """
    await asyncio.sleep(trigger.delay)
    while app.ctx.active:
      self.schedule(app.ctx.name, callback, {})
      await asyncio.sleep(trigger.interval)

  async def _run_once(self, app: App, trigger: TrigAfter, callback: Callback) -> None:
    """Wait for a delay and enqueue a callback once if the app remains active.

    Args:
      app: Application whose active state controls delivery.
      trigger: Delay in seconds before delivery.
      callback: Function enqueued after the delay.
    """
    await asyncio.sleep(trigger.delay)
    if app.ctx.active:
      self.schedule(app.ctx.name, callback, {})

  async def _run_scheduled(self, app: App, trigger: TrigAt | TrigDaily, callback: Callback) -> None:
    """Enqueue a callback at an absolute time or at each daily local-time occurrence.

    Args:
      app: Application whose local timezone and active state are used.
      trigger: Absolute datetime or daily local time schedule.
      callback: Function enqueued when the schedule is reached.
    """
    while app.ctx.active:
      local_time = app.ctx.store.local_time
      local_zone = local_time.zone
      now = local_time.now()
      if isinstance(trigger, TrigAt):
        target = trigger.when.replace(tzinfo=local_zone) if trigger.when.tzinfo is None else trigger.when.astimezone(local_zone)
        delay = (target - now).total_seconds()
        if delay < 0:
          (app.ctx.logger or self.runtime.logger).warning("TrigAt for %s is in the past and will not fire: %s", app.ctx.name, target.isoformat())
          return
      else:
        candidate = now.replace(hour=trigger.time.hour, minute=trigger.time.minute, second=trigger.time.second, microsecond=trigger.time.microsecond)
        if candidate <= now:
          candidate += dt.timedelta(days=1)
        delay = (candidate - now).total_seconds()
      await asyncio.sleep(max(delay, 0))
      if app.ctx.active:
        self.schedule(app.ctx.name, callback, {})
      if isinstance(trigger, TrigAt):
        return

  async def _run_task(self, app: App, callback: Callback, cancel: asyncio.Event) -> None:
    """Run a long-lived task callback with an event it can observe for cancellation.

    Args:
      app: Application receiving the task callback.
      callback: Function invoked with a ``cancel`` event payload.
      cancel: Event set when the task trigger is cancelled.
    """
    data: dict[str, Any] = {"cancel": cancel}
    try:
      await self._invoke_callback(app, callback, data)
    except asyncio.CancelledError:
      return
    except Exception:  # pylint: disable=broad-exception-caught
      (app.ctx.logger or self.runtime.logger).exception("Task callback failed")
      self.runtime.run_logger.warning("callback app=%s cb=%s status=failed task=1", app.ctx.name, self._callback_name(callback))

  async def _invoke_callback(self, app: App, callback: Callback, data: dict[str, Any]) -> None:
    """Invoke a callback asynchronously or in the shared executor when it is synchronous.

    Args:
      app: Application passed as the callback's first argument.
      callback: Synchronous or asynchronous callback to run.
      data: Payload passed as the callback's second argument.
    """
    if inspect.iscoroutinefunction(callback):
      await callback(app, data)
    else:
      await asyncio.get_running_loop().run_in_executor(self._executor, partial(callback, app, data))
