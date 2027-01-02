"""Event bus: queue named events and find the listeners that match them.

Public API:

  - ``EngineEvent``: immutable named event (``name``, ``data``).
  - ``EventBus(runtime)``: the event queue and the listener table of one engine:

    - ``fire(name, data=None)``: queue a named event; ignored once shutdown has begun
    - ``next_event()``: wait for the next event; ``None`` is the shutdown sentinel
    - ``stop()``: queue the shutdown sentinel
    - ``add_listener(app_name, trigger, callback)``: register a listener and return its id
    - ``remove_listener(listener_id)``: an unknown id is ignored
    - ``remove_app_listeners(app_name)``: remove every listener of an app
    - ``matching(event)``: the ``(app_name, callback)`` pairs that accept an event

Events:

  - ``state_changed``: matched by ``TrigState`` listeners on the payload key ``entity``, and the value of ``new`` against the wanted state
    (a callable must return ``True``). ``min_interval`` of the trigger drops the events that arrive within the interval.
  - Any other name is delivered to the ``TrigEvent`` listeners with that exact name. The callback receives the payload dictionary.

Behavior:

  - The bus only selects the listeners. The engine hands the callbacks to the dispatcher.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

# OWN MODULES
from ..triggers import Callback, TrigEvent, Trigger, TrigState
from ..utils_time import now_monotonic
from .runtime import Runtime


# =============================================================================
# CLASSES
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


class EventBus:
  """Queue events and select the listeners that match them.

  Attributes:
    runtime (Runtime): Shared engine state.
    events (asyncio.Queue[EngineEvent | None]): Queue of events waiting for dispatch; None signals the dispatcher to stop.
    _listeners (dict[int, tuple[str, Trigger, Callback]]): Internal. Active listeners by id, each with its app name, trigger and callback.
    _listener_next (dict[int, float]): Internal. Monotonic time before which a state trigger with ``min_interval`` accepts no further event.
    _next_listener_id (int): Internal. Counter used to assign the next listener id.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, runtime: Runtime) -> None:
    """Create the bus of one engine.

    Args:
      runtime: Shared engine state.
    """
    self.runtime = runtime
    self.events: asyncio.Queue[EngineEvent | None] = asyncio.Queue()
    self._listeners: dict[int, tuple[str, Trigger, Callback]] = {}
    self._listener_next: dict[int, float] = {}
    self._next_listener_id = 0

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def fire(self, name: str, data: dict[str, Any] | None = None) -> None:
    """Queue a named event for dispatch on the engine event loop.

    Args:
      name: Event name used to select matching listeners.
      data: Payload passed to callbacks; ``None`` becomes an empty dictionary.
    """
    if self.runtime.stopping:
      return
    self.events.put_nowait(EngineEvent(name, data or {}))

  async def next_event(self) -> EngineEvent | None:
    """Wait for the next queued event.

    Returns:
      EngineEvent | None: The event, or ``None`` when the bus was stopped.
    """
    return await self.events.get()

  def stop(self) -> None:
    """Queue the shutdown sentinel that ends ``next_event`` consumers."""
    self.events.put_nowait(None)

  def add_listener(self, app_name: str, trigger: Trigger, callback: Callback) -> int:
    """Register a trigger callback in the listener table.

    Args:
      app_name: Running application that owns the listener.
      trigger: Event or state trigger used for matching.
      callback: Function invoked when the trigger matches.

    Returns:
      int: Unique listener identifier.

    Raises:
      RuntimeError: If the application is not registered and running.
    """
    entry = self.runtime.apps.get(app_name)
    if entry is None or entry.app is None:
      raise RuntimeError(f"App '{app_name}' is not running")
    self._next_listener_id += 1
    self._listeners[self._next_listener_id] = (app_name, trigger, callback)
    return self._next_listener_id

  def remove_listener(self, listener_id: int) -> None:
    """Remove one listener; unknown identifiers are ignored.

    Args:
      listener_id: Identifier returned by ``add_listener``.
    """
    self._listeners.pop(listener_id, None)
    self._listener_next.pop(listener_id, None)

  def remove_app_listeners(self, app_name: str) -> None:
    """Remove every listener owned by an application.

    Args:
      app_name: Application name whose listeners should be removed.
    """
    for listener_id, listener in tuple(self._listeners.items()):
      if listener[0] == app_name:
        self.remove_listener(listener_id)

  def matching(self, event: EngineEvent) -> list[tuple[str, Callback]]:
    """Select the listeners that accept an event.

    Args:
      event: Event being delivered.

    Returns:
      list[tuple[str, Callback]]: The app name and callback of each matching listener.
    """
    return [
      (app_name, callback)
      for listener_id, (app_name, trigger, callback) in tuple(self._listeners.items())
      if self._trigger_matches_event(app_name, trigger, event) and self._interval_elapsed(listener_id, trigger)
    ]

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _interval_elapsed(self, listener_id: int, trigger: Trigger) -> bool:
    """Return whether a matching event passes the ``min_interval`` of a state trigger, and start the next interval when it does.

    Args:
      listener_id: Listener whose last accepted event is tracked.
      trigger: Trigger of the listener; only ``TrigState`` has a minimum interval.

    Returns:
      bool: ``True`` when the event is accepted, ``False`` when it arrives within the interval and is dropped.
    """
    if not isinstance(trigger, TrigState) or trigger.min_interval <= 0:
      return True
    now = now_monotonic()
    if now < self._listener_next.get(listener_id, 0.0):
      return False
    self._listener_next[listener_id] = now + trigger.min_interval
    return True

  def _trigger_matches_event(self, app_name: str, trigger: Trigger, event: EngineEvent) -> bool:
    """Return whether an event satisfies an event or state trigger.

    A ``new`` predicate that raises does not match; the error is logged with the application and entity.

    Args:
      app_name: Application that owns the trigger, used in the error log.
      trigger: Trigger definition to evaluate.
      event: Queued event and payload being tested.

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
          self.runtime.logger.exception("App %s: state trigger predicate for %s raised on %r", app_name, trigger.entity, value)
          return False
      return wanted == value
    return False
