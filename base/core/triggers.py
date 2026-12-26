"""Triggers: the trigger types accepted by the application runtime.

Triggers describe named events, state changes, schedules, delayed work and cancellable tasks.

Public API:

  - ``Trigger``: base class; a trigger that owns an external resource overrides ``on_create`` and ``on_cancel``.
  - ``TrigEvent(name)``: fire when the named event is published on the event bus.
  - ``TrigState(entity, new, min_interval)``: fire when the state of an entity changes, optionally to the value ``new``.
  - ``TrigEvery(delay, interval)``: run first after ``delay`` seconds and then every ``interval`` seconds.
  - ``TrigAfter(delay)``: run once after ``delay`` seconds.
  - ``TrigAt(when)``: run once at a date and time.
  - ``TrigDaily(time)``: run every day at a local time of day.
  - ``TrigTask``: a cancellable long-running task; the callback data carries a ``cancel`` value.
  - ``Callback``: type of a callback, ``(app, data) -> Any``, synchronous or asynchronous.
  - ``iscancelled``: whether cancellation was requested in the callback data.
  - ``cancellable_sleep``: sleep that returns False as soon as cancellation is requested.

Events:

  - ``data["cancel"]`` of a task callback is an event with ``is_set()`` or a boolean.

Behavior:

  - Triggers are frozen dataclasses and validate their values: a negative ``min_interval`` or ``delay`` and a non-positive ``interval`` raise ``ValueError``.
  - ``min_interval`` of ``TrigState`` makes the engine discard changes that arrive sooner than that many seconds after the last accepted one, before a callback is queued; a change that does not match ``new`` does not use up the interval.
  - The engine calls ``on_create`` before the trigger starts and ``on_cancel`` after it stopped, on its event loop thread; an exception in ``on_create`` stops the registration.
  - ``cancellable_sleep`` checks the cancellation about every 0.1 seconds; negative durations count as zero.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

# STANDARD LIBRARY
import asyncio
import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeAlias

# OWN MODULES


# =============================================================================
# TRIGGER TYPES
# =============================================================================
class Trigger:
  """Base class for application triggers.

  A trigger that owns an external resource, such as a broker subscription, overrides the two hooks. The engine calls them on its event loop
  thread: ``on_create`` before the trigger starts and ``on_cancel`` after it stopped.
  """

  def on_create(self, app: Any) -> None:
    """Acquire resources of this trigger; an exception stops the registration.

    Args:
      app (Any): App that registers the trigger.
    """

  def on_cancel(self, app: Any) -> None:
    """Release resources acquired by ``on_create``.

    Args:
      app (Any): App that owns the trigger.
    """


@dataclass(frozen=True)
class TrigEvent(Trigger):
  """Fire when the named event is published on the event bus.

  Attributes:
    name (str): Event name used for subscription matching.
  """

  name: str


@dataclass(frozen=True)
class TrigState(Trigger):
  """Fire when an entity state changes, optionally matching a new value.

  Attributes:
    entity (str): Home Assistant entity identifier to monitor.
    new (Any): Optional expected new state; ``None`` accepts any new state.
    min_interval (float): Minimum seconds between two accepted changes; the engine discards changes that arrive sooner, before a callback is
      queued. A change that does not match ``new`` does not use up the interval. 0 accepts every change. It limits the rate of accepted events
      and is unrelated to the repeat period ``interval`` of ``TrigEvery``.
  """

  entity: str
  new: Any = None
  min_interval: float = 0

  def __post_init__(self) -> None:
    """Validate that the minimum interval is not negative.

    Raises:
      ValueError: The minimum interval is negative.
    """
    if self.min_interval < 0:
      raise ValueError("TrigState min_interval must not be negative")


@dataclass(frozen=True)
class TrigEvery(Trigger):
  """Run first after a delay and then repeatedly at a fixed interval.

  Attributes:
    delay (float): Initial delay before the first callback, in seconds.
    interval (float): Time between subsequent callbacks, in seconds; must be positive.
  """

  delay: float
  interval: float

  def __post_init__(self) -> None:
    """Validate that the initial delay is non-negative and the interval is positive.

    Raises:
      ValueError: The delay is negative.
    """
    if self.delay < 0:
      raise ValueError("TrigEvery delay must not be negative")
    if self.interval <= 0:
      raise ValueError("TrigEvery interval must be positive")


@dataclass(frozen=True)
class TrigAfter(Trigger):
  """Run once after a specified delay.

  Attributes:
    delay (float): Delay before the callback, in seconds; must not be negative.
  """

  delay: float

  def __post_init__(self) -> None:
    """Validate that the delay is non-negative.

    Raises:
      ValueError: The delay is negative or the interval is not positive.
    """
    if self.delay < 0:
      raise ValueError("TrigAfter delay must not be negative")


@dataclass(frozen=True)
class TrigAt(Trigger):
  """Run once at a specified date and time.

  Attributes:
    when (dt.datetime): Target date and time for the callback.
  """

  when: dt.datetime


@dataclass(frozen=True)
class TrigDaily(Trigger):
  """Run at a specified time of day.

  Attributes:
    time (dt.time): Local time of day at which the callback should run.
  """

  time: dt.time


@dataclass(frozen=True)
class TrigTask(Trigger):
  """Describe cancellable long-running work scheduled by an application.

  This marker trigger causes the engine to provide a cancellation value in callback data.
  """


# =============================================================================
# TRIGGER HELPERS
# =============================================================================
Callback: TypeAlias = Callable[[Any, dict[str, Any]], Any]


def iscancelled(data: dict[str, Any]) -> bool:
  """Return whether cancellation was requested for a task callback.

  Args:
    data (dict[str, Any]): Callback payload whose ``cancel`` value may be an event or boolean.

  Returns:
    bool: ``True`` when cancellation was requested, otherwise ``False``.
  """
  cancel = data.get("cancel")
  if cancel is None:
    return False
  return bool(cancel.is_set()) if hasattr(cancel, "is_set") else bool(cancel)


async def cancellable_sleep(data: dict[str, Any], seconds: float) -> bool:
  """Sleep in short intervals, returning false when task cancellation is requested.

  Args:
    data (dict[str, Any]): Callback payload whose ``cancel`` value may be an event or boolean.
    seconds (float): Maximum sleep duration, in seconds; negative values are treated as zero.

  Returns:
    bool: ``True`` when the duration elapsed, or ``False`` when cancellation was requested.
  """
  deadline = asyncio.get_running_loop().time() + max(seconds, 0.0)
  while True:
    if iscancelled(data):
      return False
    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
      return True
    await asyncio.sleep(min(0.1, remaining))
