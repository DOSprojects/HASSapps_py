"""Timeseries: open named timeseries connections and give applications non-blocking point writes and queries.

The integration opens the connections under ``integrations.timeseries``. A backend such as InfluxDB registers a factory under ``BACKENDS_KEY``
before this integration starts, so list the backend before ``timeseries`` in ``integrations.core``.

Written points wait in a bounded queue per connection; one background task sends them in batches. A slow server delays the batch, not the application,
and a full queue drops the new point with a warning.

Public API:

  - ``TimeseriesError``: a write or query failed, or a query returned more rows than allowed.
  - ``Point``: one timeseries sample.
  - ``TimeseriesBackend``: the contract of a backend, async access to one server.

    - ``write(points)``: store the points in one request
    - ``query(query, *, limit)``: run a query
    - ``close()``: close the connection
  - ``Timeseries``: one connection with a bounded write queue and a background batch writer.

    - ``write(point)``: queue one point without waiting for the server; return whether it was queued
    - ``query(query, *, limit)``: run a query on the backend; queued writes are not awaited first
    - ``stop()``: stop the writer, send every queued point and close the backend
  - ``TimeseriesManager``: holds the started connections by name.

    - ``register_backend(engine, backend, factory)``: make a backend available to the connections
    - ``get_timeseries(app, name)``: the started connection for an application
    - ``stop()``: flush and close every connection
  - ``start_from_config(engine, store)``: open the connections under ``integrations.timeseries.connections``.

Settings:

  - ``backend``: the registered backend that serves the connection.
  - ``batch_size``: points per batch (default 500).
  - ``flush_interval``: seconds to wait for a batch to fill (default 1.0).
  - ``queue_size``: points held per connection (default 10000).

Behavior:

  - A full queue drops the new point with a warning.
  - Raises ``ValueError`` when a connection is not a mapping, names a backend that is not registered, or has invalid batch settings.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import logging
import math
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# OWN MODULES
from core import Engine, ProjectStore

# =============================================================================
# GLOBALS
# =============================================================================
BACKENDS_KEY = "timeseries_backends"
DEFAULT_BATCH_SIZE = 500
DEFAULT_FLUSH_INTERVAL = 1.0
DEFAULT_QUEUE_SIZE = 10000
_LOGGER = logging.getLogger(__name__)

BackendFactory = Callable[[str, Mapping[str, Any], Path], "TimeseriesBackend"]
FieldValue = float | int | bool | str

# =============================================================================
# TYPES
# =============================================================================
class TimeseriesError(Exception):
  """A timeseries write or query failed, or a query returned more rows than allowed."""


@dataclass(frozen=True)
class Point:
  """One timeseries sample.

  Attributes:
    measurement (str): Series name.
    fields (Mapping[str, FieldValue]): Values stored with the sample; at least one. Floats must be finite.
    tags (Mapping[str, str]): Indexed string labels; keys and values must not be empty.
    time_ns (int): Sample time in nanoseconds since the Unix epoch; defaults to the time the point is created.

  Raises:
    ValueError: The measurement or a key is empty, there are no fields, or a float is not finite.
  """

  measurement: str
  fields: Mapping[str, FieldValue]
  tags: Mapping[str, str] = field(default_factory=dict)
  time_ns: int = field(default_factory=time.time_ns)

  def __post_init__(self) -> None:
    """Validate the measurement, field and tag names, and that float values are finite."""
    if not self.measurement:
      raise ValueError("timeseries point needs a measurement")
    if not self.fields:
      raise ValueError(f"timeseries point {self.measurement} needs at least one field")
    if any(not key for key in self.fields) or any(not key or not value for key, value in self.tags.items()):
      raise ValueError(f"timeseries point {self.measurement} has an empty tag or field name")
    for key, value in self.fields.items():
      if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"timeseries point {self.measurement} field {key} is not a finite number")


# =============================================================================
# BACKEND CONTRACT (ABSTRACT, IMPLEMENTED BY BACKENDS)
# =============================================================================
class TimeseriesBackend(ABC):
  """Contract that every timeseries backend implements: async access to one timeseries server.

  A backend class such as ``InfluxDbBackend`` subclasses this and implements every method. Applications do not use a backend directly; they use the
  ``Timeseries`` that wraps it.

  Attributes:
    name (str): Connection name used in the configuration.
  """

  name: str

  @abstractmethod
  async def write(self, points: Sequence[Point]) -> None:
    """Store the points in one request.

    Args:
      points (Sequence[Point]): Points to store.

    Raises:
      TimeseriesError: The server rejected or did not receive the points.
    """

  @abstractmethod
  async def query(self, query: str, *, limit: int) -> list[dict[str, str]]:
    """Run a query.

    Args:
      query (str): Query text in the language of the backend.
      limit (int): Maximum number of rows to return.

    Returns:
      list[dict[str, str]]: Rows as column-name dictionaries with string values.

    Raises:
      TimeseriesError: The query failed or returned more than ``limit`` rows.
    """

  @abstractmethod
  async def close(self) -> None:
    """Close the connection."""


# =============================================================================
# TIMESERIES CONNECTION (WRAPS A BACKEND, USED BY APPLICATIONS)
# =============================================================================
class Timeseries:
  """One connection with a bounded write queue and a background batch writer.

  Attributes:
    name (str): Connection name from the configuration.
    dropped (int): Points discarded because the queue was full.
  """

  def __init__(self, name: str, backend: TimeseriesBackend, *, batch_size: int, flush_interval: float, queue_size: int, engine: Engine | None = None) -> None:
    """Create a connection; the writer task starts with the first point.

    Args:
      name (str): Connection name from the configuration.
      backend (TimeseriesBackend): Server access used to send batches and run queries.
      batch_size (int): Maximum number of points per write request.
      flush_interval (float): Seconds to wait for more points before sending a partial batch.
      queue_size (int): Maximum number of queued points.
      engine (Engine | None): Engine that receives the health of the link `timeseries:<name>`; no reporting when omitted.
    """
    self.name = name
    self._engine = engine
    self.dropped = 0
    self._backend = backend
    self._batch_size = batch_size
    self._flush_interval = flush_interval
    self._queue: asyncio.Queue[Point] = asyncio.Queue(maxsize=queue_size)
    self._inflight: list[Point] = []
    self._task: asyncio.Task[None] | None = None

  def write(self, point: Point) -> bool:
    """Queue one point without waiting for the server.

    Must be called while the event loop runs.

    Args:
      point (Point): Point to send with the next batch.

    Returns:
      bool: ``True`` when queued; ``False`` when the queue is full, which also logs a warning.
    """
    self._ensure_writer()
    try:
      self._queue.put_nowait(point)
    except asyncio.QueueFull:
      self.dropped += 1
      _LOGGER.warning("Timeseries connection %s queue full; dropped point %s (%d dropped)", self.name, point.measurement, self.dropped)
      return False
    return True

  async def query(self, query: str, *, limit: int) -> list[dict[str, str]]:
    """Run a query on the backend; queued writes are not awaited first.

    Args:
      query (str): Query text in the language of the backend.
      limit (int): Maximum number of rows to return.

    Returns:
      list[dict[str, str]]: Rows as column-name dictionaries with string values.

    Raises:
      TimeseriesError: The query failed or returned more than ``limit`` rows.
    """
    try:
      rows = await self._backend.query(query, limit=limit)
    except TimeseriesError as error:
      self._report("fail", str(error))
      raise
    self._report("ok")
    return rows

  async def stop(self) -> None:
    """Stop the writer, send every queued point, and close the backend."""
    if self._task is not None:
      self._task.cancel()
      await asyncio.gather(self._task, return_exceptions=True)
      self._task = None
    self._inflight.extend(self._drain())
    while self._inflight:
      await self._send(self._inflight[: self._batch_size])
      del self._inflight[: self._batch_size]
    await self._backend.close()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Private methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  def _ensure_writer(self) -> None:
    """Start the background writer when it is not running."""
    if self._task is None or self._task.done():
      self._task = asyncio.get_running_loop().create_task(self._flush_loop())

  def _drain(self) -> list[Point]:
    """Remove and return every queued point."""
    points = []
    while not self._queue.empty():
      points.append(self._queue.get_nowait())
    return points

  async def _flush_loop(self) -> None:
    """Collect points into batches of ``batch_size`` or ``flush_interval`` seconds and send them, until cancelled."""
    loop = asyncio.get_running_loop()
    while True:
      self._inflight.append(await self._queue.get())
      deadline = loop.time() + self._flush_interval
      while len(self._inflight) < self._batch_size:
        remaining = deadline - loop.time()
        if remaining <= 0:
          break
        try:
          self._inflight.append(await asyncio.wait_for(self._queue.get(), remaining))
        except TimeoutError:
          break
      await self._send(self._inflight)
      self._inflight = []

  async def _send(self, batch: Sequence[Point]) -> None:
    """Write one batch; a rejected batch is logged and dropped."""
    try:
      await self._backend.write(batch)
    except TimeseriesError as error:
      _LOGGER.error("Timeseries connection %s dropped %d points: %s", self.name, len(batch), error)
      self._report("fail", str(error))
    else:
      self._report("ok")

  def _report(self, event: str, message: str = "") -> None:
    """Report `ok` or `fail` for the health link `timeseries:<name>`."""
    if self._engine is not None:
      self._engine.link_event(f"timeseries:{self.name}", event, message[:300])


# =============================================================================
# TIMESERIES MANAGER
# =============================================================================
class TimeseriesManager:
  """Hold the started timeseries connections by name.

  Attributes:
    connections (dict[str, Timeseries]): Open connections keyed by the name used in the configuration.
  """

  def __init__(self, connections: dict[str, Timeseries]) -> None:
    """Hold the started connections.

    Args:
      connections (dict[str, Timeseries]): Open connections keyed by configuration name.
    """
    self.connections = connections

  async def stop(self) -> None:
    """Flush and close every connection."""
    for name, connection in self.connections.items():
      await connection.stop()
      _LOGGER.info("Timeseries connection %s closed", name)
    self.connections.clear()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  @classmethod
  def register_backend(cls, engine: Engine, backend: str, factory: BackendFactory) -> None:
    """Make a backend available to ``integrations.timeseries`` connections.

    Args:
      engine (Engine): Engine that holds the backend registry.
      backend (str): Name used as ``backend`` in a connection, for example ``influxdb``.
      factory (BackendFactory): Called as ``factory(name, options, project_root)`` to open one connection.
    """
    engine.integrations.setdefault(BACKENDS_KEY, {})[backend] = factory

  @classmethod
  def get_timeseries(cls, app: Any, name: str) -> Timeseries:
    """Return a started connection for an application.

    Args:
      app (Any): Application whose engine holds the started timeseries integration.
      name (str): Connection name from ``integrations.timeseries.connections``.

    Returns:
      Timeseries: The started connection.

    Raises:
      RuntimeError: The timeseries integration did not start.
      KeyError: No connection with this name is configured.
    """
    manager = app.ctx.engine.integrations.get("timeseries")
    if manager is None:
      raise RuntimeError("timeseries integration is not started")
    try:
      return manager.connections[name]
    except KeyError:
      raise KeyError(f"timeseries connection {name!r} is not configured") from None


# =============================================================================
# START
# =============================================================================
def start_from_config(engine: Engine, store: ProjectStore) -> None:
  """Open the connections under ``integrations.timeseries.connections``.

  Each connection accepts ``batch_size``, ``flush_interval`` (seconds) and ``queue_size`` next to its backend options.

  Args:
    engine (Engine): Engine that receives the started connections.
    store (ProjectStore): Project configuration with the optional ``connections`` mapping.

  Raises:
    ValueError: A connection is not a mapping, names a backend that is not registered, or has invalid batch settings.
  """
  config = store.config.get("integrations", {}).get("timeseries") or {}
  connections = config.get("connections") or {}
  backends = engine.integrations.get(BACKENDS_KEY, {})
  opened: dict[str, Timeseries] = {}
  for name, options in connections.items():
    if not isinstance(options, Mapping):
      raise ValueError(f"timeseries connection {name} must be a mapping")
    backend = options.get("backend")
    factory = backends.get(backend)
    if factory is None:
      raise ValueError(
        f"timeseries connection {name} uses backend {backend!r}, which is not registered; "
        "list the backend integration (for example timeseries_influxdb) before timeseries in integrations.core"
      )
    settings = _batch_settings(name, options)
    opened[name] = Timeseries(name, factory(name, options, store.project_root), engine=engine, **settings)
    engine.link_expect(f"timeseries:{name}")
  engine.integrations["timeseries"] = TimeseriesManager(opened)


def _batch_settings(name: str, options: Mapping[str, Any]) -> dict[str, Any]:
  """Return the batch and queue settings of one connection.

  Args:
    name (str): Connection name, used in the error message.
    options (Mapping[str, Any]): Connection settings with optional ``batch_size``, ``flush_interval`` and ``queue_size``.

  Returns:
    dict[str, Any]: Keyword arguments for ``Timeseries``.

  Raises:
    ValueError: A setting is not positive.
  """
  batch_size = int(options.get("batch_size", DEFAULT_BATCH_SIZE))
  flush_interval = float(options.get("flush_interval", DEFAULT_FLUSH_INTERVAL))
  queue_size = int(options.get("queue_size", DEFAULT_QUEUE_SIZE))
  if batch_size <= 0 or flush_interval <= 0 or queue_size <= 0:
    raise ValueError(f"timeseries connection {name} needs positive batch_size, flush_interval and queue_size")
  return {"batch_size": batch_size, "flush_interval": flush_interval, "queue_size": queue_size}
