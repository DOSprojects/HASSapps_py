"""Health: track application callback health and external integration links.

The runtime records callback outcomes, timing, restarts, and link connectivity for monitoring.

Public API:

  - ``StopType``: outcome of a callback: ``ok``, ``error``, ``soft``, ``silent`` or ``spawn``.
  - ``AppLockTimeout``: ``TimeoutError`` raised when an application callback keeps its lock too long (``app``, ``seconds``).
  - ``AppStats``: counts, status and timing of one application:

    - ``mark_started()``: status ``running``, with the heartbeat and run times reset to now
    - ``record_callback_result(callback, stop_type)``: count one outcome in the totals and per callback name, and set the last run time
    - ``get_callback_counts(counters)``: ``run`` (the total), ``ok``, ``fail``, ``soft``, ``silent`` and ``spawn``
    - ``get_app_health_snapshot(name)``: a report row with status, ``stopinfo``, ``today``, ``restarts``, ``last_run`` and ``heartbeat`` ages in seconds
  - ``LinkState``: health of one external link (status, message, reconnect and retry counters, success and failure counts):

    - ``get_link_health_snapshot()``: the report row of the link
  - ``LinkRegistry``: the links by name:

    - ``expect_link(name, expect_every=None)``: get or create a link and mark it expected
    - ``remove_link(name)``
    - ``mark_healthy(name, message)``, ``mark_failed(name, message)``, ``mark_unavailable(name, message)``
    - ``increment_reconnects(name)``, ``increment_retries(name)``
    - ``get_all_link_health_snapshots()``: the rows sorted by link name
  - ``LinkReporter(registry)``: the short interface that integrations and apps use to report a link (``engine.link``):

    - ``expect(name, expect_every=None)``, ``ok(name, message="")``, ``fail(name, message="")``, ``unavailable(name, message="")``
    - ``reconnect(name)``, ``retry(name)``, ``remove(name)``, ``snapshot()``
    - ``event(name, event, message="")``: ``ok``, ``fail``, ``retry`` or ``reconnect``, for pipeline steps; any other value raises ``ValueError``

Behavior:

  - Timestamps are monotonic seconds. An age of ``-1`` in a snapshot means the event never happened.
  - A link that is marked before it is expected is created as expected. A new link has the status ``unknown``.
  - An ``ok`` link without a success for longer than ``expect_every`` seconds reports ``stale``; 0 disables the check.
  - ``LinkRegistry`` guards its links with a re-entrant lock, so integrations may call it from any thread.
  - ``AppStats`` has no lock; the engine updates it from the event loop.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

# STANDARD LIBRARY
import logging
import threading
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

# OWN MODULES
from .utils_time import monotonic_age_sec, now_monotonic

# =============================================================================
# GLOBALS
# =============================================================================
_LOGGER = logging.getLogger("hassapps.engine")


# =============================================================================
# EXCEPTIONS AND ENUMS
# =============================================================================
class StopType(StrEnum):
  """Classify the outcome of an application callback."""

  OK = "ok"
  ERROR = "error"
  SOFT = "soft"
  SILENT = "silent"
  SPAWN = "spawn"


class AppLockTimeout(TimeoutError):
  """Raised when an application callback keeps its lock too long."""

  def __init__(self, app: str, seconds: float) -> None:
    """Create an error describing an application lock timeout.

    Args:
      app: Name of the application whose callback lock remained held.
      seconds: Maximum lock duration that was exceeded, in seconds.
    """
    super().__init__(f"App '{app}' did not release its lock within {seconds}s")
    self.app = app
    self.seconds = seconds


# =============================================================================
# APPLICATION HEALTH
# =============================================================================
@dataclass
class AppStats:
  """Maintain callback counts, status, and timing for one application.

  Attributes:
    status (str): Current lifecycle or health status of the application.
    stopinfo (str): Diagnostic information about the most recent stop.
    ts_heartbeat (float): Monotonic timestamp of the most recent heartbeat.
    ts_run (float): Monotonic timestamp of the most recent callback completion.
    ts_restart (float): Monotonic timestamp associated with the most recent restart.
    delay (float): Current restart delay, in seconds.
    restarts (int): Number of supervised restarts.
    counters (dict[StopType, int]): Aggregate callback outcome counts.
    daily_base (dict[StopType, int]): Counts captured at the start of the current daily period.
    callbacks (dict[str, dict[StopType, int]]): Outcome counts grouped by callback name.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  status: str = "stopped"
  stopinfo: str = ""
  ts_heartbeat: float = 0.0
  ts_run: float = 0.0
  ts_restart: float = 0.0
  delay: float = 0.0
  restarts: int = 0
  counters: dict[StopType, int] = field(default_factory=dict)
  daily_base: dict[StopType, int] = field(default_factory=dict)
  callbacks: dict[str, dict[StopType, int]] = field(default_factory=dict)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def mark_started(self) -> None:
    """Mark the application as running and initialize its heartbeat and run timestamps."""
    now = now_monotonic()
    self.status = "running"
    self.ts_heartbeat = now
    self.ts_run = now

  def record_callback_result(self, callback: str, stop_type: StopType) -> None:
    """Record one callback outcome in aggregate and per-callback counters.

    Args:
      callback: Callback name used to group the outcome.
      stop_type: Outcome category to increment.
    """
    self.counters[stop_type] = self.counters.get(stop_type, 0) + 1
    per_callback = self.callbacks.setdefault(callback, {})
    per_callback[stop_type] = per_callback.get(stop_type, 0) + 1
    self.ts_run = now_monotonic()

  def get_callback_counts(self, counters: dict[StopType, int]) -> dict[str, int]:
    """Convert typed callback counters to the named fields used in health reports.

    Args:
      counters: Outcome counts to summarize.

    Returns:
      dict[str, int]: Counts for all outcomes plus their total under ``run``.
    """
    return {
      "run": sum(counters.values()),
      "ok": counters.get(StopType.OK, 0),
      "fail": counters.get(StopType.ERROR, 0),
      "soft": counters.get(StopType.SOFT, 0),
      "silent": counters.get(StopType.SILENT, 0),
      "spawn": counters.get(StopType.SPAWN, 0),
    }

  def get_app_health_snapshot(self, name: str) -> dict[str, Any]:
    """Build a health-report row with status, ages and counts.

    Args:
      name: Application name to include in the report.

    Returns:
      dict[str, Any]: Serializable health data for this application.
    """

    now = now_monotonic()
    row: dict[str, Any] = dict(self.get_callback_counts(self.counters))
    row.update(
      {
        "name": name,
        "status": self.status,
        "stopinfo": self.stopinfo,
        "today": sum(self.counters.values()) - sum(self.daily_base.values()),
        "restarts": self.restarts,
        "last_run": monotonic_age_sec(self.ts_run, now),
        "heartbeat": monotonic_age_sec(self.ts_heartbeat, now),
      }
    )
    return row


# =============================================================================
# EXTERNAL LINK HEALTH
# =============================================================================
@dataclass
class LinkState:
  """Store the current health and activity counters for one external link.

  Attributes:
    name (str): Stable link name used in health reports.
    expected (bool): Whether the link is expected to be available.
    status (str): Current status such as ``unknown``, ``ok``, or ``fail``.
    message (str): Most recent status detail.
    since (float): Monotonic timestamp when the current status began.
    reconnects (int): Number of reconnects recorded for the link.
    retries (int): Number of retries recorded for the link.
    n_ok (int): Number of successes recorded for the link.
    n_fail (int): Number of failures recorded for the link.
    last_ok (float): Monotonic timestamp of the last success; 0 means never.
    expect_every (float): Largest seconds without a success before an ``ok`` link reports ``stale``; 0 disables the check.
    group (str): Report group; the monitor sensor lists the links of one group together. Default ``links``.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  name: str
  expected: bool = True
  status: str = "unknown"
  message: str = ""
  since: float = 0.0
  reconnects: int = 0
  retries: int = 0
  n_ok: int = 0
  n_fail: int = 0
  last_ok: float = 0.0
  expect_every: float = 0.0
  group: str = "links"

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def get_link_health_snapshot(self) -> dict[str, Any]:
    """Return the link state in the shape used by health reports.

    An ``ok`` link without a success for longer than ``expect_every`` seconds reports ``stale``; the time since ``since`` counts when it never succeeded.

    Returns:
      dict[str, Any]: Link name, group, expected state, status, message, age, last success age, and counters.
    """
    now = now_monotonic()
    status = self.status
    if status == "ok" and self.expect_every > 0 and now - (self.last_ok or self.since) > self.expect_every:
      status = "stale"
    return {
      "name": self.name,
      "group": self.group,
      "expected": self.expected,
      "status": status,
      "message": self.message,
      "age": monotonic_age_sec(self.since, now),
      "last_ok": monotonic_age_sec(self.last_ok, now),
      "reconnect": self.reconnects,
      "retry": self.retries,
      "n_ok": self.n_ok,
      "n_fail": self.n_fail,
    }


# =============================================================================
# LINK REGISTRY CLASS
# =============================================================================
class LinkRegistry:
  """Health state for external links used by apps and integrations.

  Attributes:
    links (dict[str, LinkState]): Registered external link states by name.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self) -> None:
    """Initialize the instance."""
    self.links: dict[str, LinkState] = {}
    self._lock = threading.RLock()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def expect_link(self, name: str, expect_every: float | None = None, group: str | None = None) -> LinkState:
    """Get or create a link and mark it as expected to be available.

    Args:
      name: Stable name of the external link.
      expect_every: Seconds without a success before an ``ok`` link reports ``stale``; ``None`` keeps the current value.
      group: Report group of the link; ``None`` keeps the current group (``links`` for a new link).

    Returns:
      LinkState: Mutable state record for the named link.
    """
    with self._lock:
      link = self.links.setdefault(name, LinkState(name))
      link.expected = True
      if expect_every is not None:
        link.expect_every = expect_every
      if group is not None:
        link.group = group
      return link

  def remove_link(self, name: str) -> None:
    """Remove an external link from the registry if it exists.

    Args:
      name: Stable name of the link to remove.
    """
    with self._lock:
      self.links.pop(name, None)

  def mark_healthy(self, name: str, message: str = "") -> None:
    """Mark an external link as healthy and update its status message and timestamp.

    Args:
      name: Stable name of the external link.
      message: Optional diagnostic detail to expose in health reports.
    """
    with self._lock:
      link = self.expect_link(name)
      link.status, link.message, link.since = "ok", message, now_monotonic()
      link.last_ok = link.since
      link.n_ok += 1

  def mark_failed(self, name: str, message: str = "") -> None:
    """Mark an external link as failed and update its status message and timestamp.

    Args:
      name: Stable name of the external link.
      message: Optional failure detail to expose in health reports.
    """
    with self._lock:
      link = self.expect_link(name)
      changed = link.status != "fail"
      link.status, link.message, link.since = "fail", message, now_monotonic()
      link.n_fail += 1
    if changed:
      _LOGGER.warning("Link %s failed: %s", name, message or "no detail")

  def mark_unavailable(self, name: str, message: str = "") -> None:
    """Mark an external link as unavailable and update its status message and timestamp.

    Args:
      name: Stable name of the external link.
      message: Optional availability detail to expose in health reports.
    """
    with self._lock:
      link = self.expect_link(name)
      changed = link.status != "unavailable"
      link.status, link.message, link.since = "unavailable", message, now_monotonic()
    if changed:
      _LOGGER.warning("Link %s unavailable: %s", name, message or "no detail")

  def increment_reconnects(self, name: str) -> None:
    """Increment the reconnect counter for an external link.

    Args:
      name: Stable name of the external link.
    """
    with self._lock:
      self.expect_link(name).reconnects += 1

  def increment_retries(self, name: str) -> None:
    """Increment the retry counter for an external link.

    Args:
      name: Stable name of the external link.
    """
    with self._lock:
      self.expect_link(name).retries += 1

  def get_all_link_health_snapshots(self) -> list[dict[str, Any]]:
    """Return all registered link states in registration order.

    Returns:
      list[dict[str, Any]]: Serializable health rows for the registered links.
    """
    with self._lock:
      return [link.get_link_health_snapshot() for link in self.links.values()]


# =============================================================================
# LINK REPORTER CLASS
# =============================================================================
class LinkReporter:
  """Report the health of external links through short method names.

  Attributes:
    registry (LinkRegistry): Registry that stores the link states.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def __init__(self, registry: LinkRegistry) -> None:
    """Wrap a link registry.

    Args:
      registry: Registry that stores the link states.
    """
    self.registry = registry

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def expect(self, name: str, expect_every: float | None = None, group: str | None = None) -> None:
    """Mark a link as expected to be available.

    Args:
      name: Link identifier tracked by the registry.
      expect_every: Seconds without a success before an ``ok`` link reports ``stale``; ``0`` disables the check, ``None`` keeps it.
      group: Report group of the link; ``None`` keeps the current group (``links`` for a new link).
    """
    self.registry.expect_link(name, expect_every, group)

  def ok(self, name: str, message: str = "") -> None:
    """Record a successful link check.

    Args:
      name: Link identifier tracked by the registry.
      message: Optional detail stored with the success state.
    """
    self.registry.mark_healthy(name, message)

  def fail(self, name: str, message: str = "") -> None:
    """Record that a link failed.

    Args:
      name: Link identifier tracked by the registry.
      message: Optional failure detail exposed in health snapshots.
    """
    self.registry.mark_failed(name, message)

  def unavailable(self, name: str, message: str = "") -> None:
    """Record that a link is unavailable.

    Args:
      name: Link identifier tracked by the registry.
      message: Optional availability detail exposed in health snapshots.
    """
    self.registry.mark_unavailable(name, message)

  def reconnect(self, name: str) -> None:
    """Record a link reconnection attempt.

    Args:
      name: Link identifier tracked by the registry.
    """
    self.registry.increment_reconnects(name)

  def retry(self, name: str) -> None:
    """Record a link retry attempt.

    Args:
      name: Link identifier tracked by the registry.
    """
    self.registry.increment_retries(name)

  def event(self, name: str, event: str, message: str = "") -> None:
    """Record one named link event; the entry point for pipeline steps.

    Args:
      name: Link identifier tracked by the registry.
      event: One of ``ok``, ``fail``, ``retry`` or ``reconnect``.
      message: Optional detail stored with ``ok`` and ``fail``.

    Raises:
      ValueError: If ``event`` is unknown.
    """
    if event == "ok":
      self.ok(name, message)
    elif event == "fail":
      self.fail(name, message)
    elif event == "retry":
      self.retry(name)
    elif event == "reconnect":
      self.reconnect(name)
    else:
      raise ValueError(f"Unknown link event: {event}")

  def remove(self, name: str) -> None:
    """Remove a link from health tracking.

    Args:
      name: Link identifier to remove.
    """
    self.registry.remove_link(name)

  def snapshot(self) -> list[dict[str, Any]]:
    """Return the health rows of all links.

    Returns:
      list[dict[str, Any]]: Link status dictionaries suitable for a health report.
    """
    return self.registry.get_all_link_health_snapshots()
