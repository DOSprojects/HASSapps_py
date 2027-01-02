"""Database: open named database connections and give applications async access to them.

The integration opens the connections under ``integrations.database``. A backend such as SQLite registers a factory under ``BACKENDS_KEY`` before
this integration starts, so list the backend before ``database`` in ``integrations.core``. Every connection is wrapped so failed and slow statements
are logged to the ``database`` integration log and the connection reports its health as engine link ``database:<name>``.

Public API:

  - ``DatabaseError``: a statement failed or returned more rows than allowed.
  - ``DatabaseBackend``: the contract of a backend, async access to one connection.

    - ``execute(sql, params=(), *, timeout=5)``: run a statement that returns no rows and commit it
    - ``query(sql, params=(), *, timeout=5, limit=1000, max_bytes=1048576)``: run a query and return each row as a column-name dictionary
    - ``close()``: close the connection
  - ``Database``: wraps one backend connection with the same ``execute``, ``query`` and ``close``.
  - ``DatabaseManager``: holds the started connections by name.

    - ``register_backend(engine, backend, factory)``: make a backend available to the connections
    - ``get_database(app, name)``: the started connection for an application
    - ``stop()``: close every connection
  - ``start_from_config(engine, store)``: open the connections under ``integrations.database.connections``.

Settings:

  - ``connections.<name>.backend``: the registered backend that serves the connection.
  - ``connections.<name>.slow_query``: seconds after which a statement is logged as slow (default 1.0).

Behavior:

  - Failed and slow statements are logged to the ``database`` integration log.
  - Each connection reports its health as engine link ``database:<name>``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

# OWN MODULES
from core import Engine, ProjectStore
from core.utils import shorten
from core.utils_time import now_monotonic

# =============================================================================
# GLOBALS
# =============================================================================
BACKENDS_KEY = "database_backends"
DEFAULT_SLOW_QUERY = 1.0
_LOGGER = logging.getLogger(__name__)

BackendFactory = Callable[[str, Mapping[str, Any], Path], "DatabaseBackend"]

# =============================================================================
# TYPES
# =============================================================================
class DatabaseError(Exception):
  """A database statement failed or returned more rows than allowed."""


# =============================================================================
# BACKEND CONTRACT (ABSTRACT, IMPLEMENTED BY BACKENDS)
# =============================================================================
class DatabaseBackend(ABC):
  """Contract that every database backend implements: async access to one database connection.

  A backend class such as ``SqliteBackend`` subclasses this and implements every method. Parameters are passed separately from the SQL text, so values
  are never pasted into the statement. Applications do not use a backend directly; they use the ``Database`` that wraps it.

  Attributes:
    name (str): Connection name used in the configuration.
  """

  name: str

  @abstractmethod
  async def execute(self, sql: str, params: Sequence[Any] | Mapping[str, Any] = (), *, timeout: float = 5) -> int:  # noqa: ASYNC109
    """Run a statement that returns no rows, such as INSERT, UPDATE, DELETE, or DDL, and commit it.

    Args:
      sql: Statement text with parameter placeholders.
      params: Values bound to the placeholders.
      timeout: Maximum duration of the statement, in seconds.

    Returns:
      int: Row count reported by the backend; DDL may report -1.

    Raises:
      DatabaseError: The statement failed.
    """

  @abstractmethod
  async def query(
    self, sql: str, params: Sequence[Any] | Mapping[str, Any] = (), *, timeout: float = 5, limit: int = 1000, max_bytes: int = 1_048_576  # noqa: ASYNC109
  ) -> list[dict[str, Any]]:
    """Run a query and return each row as a column-name dictionary.

    A statement that writes and returns rows, such as ``INSERT ... RETURNING``, is committed too.

    Args:
      sql: Query text with parameter placeholders.
      params: Values bound to the placeholders.
      timeout: Maximum duration of the query, in seconds.
      limit: Maximum number of rows allowed.
      max_bytes: Maximum size of the text and binary values of all rows together.

    Returns:
      list[dict[str, Any]]: The result rows.

    Raises:
      DatabaseError: The query failed, or returned more than ``limit`` rows or ``max_bytes`` of data.
    """

  @abstractmethod
  async def close(self) -> None:
    """Close the connection."""


# =============================================================================
# DATABASE CONNECTION (WRAPS A BACKEND, USED BY APPLICATIONS)
# =============================================================================
class Database:
  """Wrap one backend connection to log failed and slow statements and report its health to the engine.

  This is the connection that applications get from ``DatabaseManager.get_database``.

  The connection is the engine link ``database:<name>``: ``ok`` after a statement that succeeds, ``fail`` after one that raises ``DatabaseError`` or
  ``TimeoutError``. Failed and slow statements go to the ``database`` integration log. Only the SQL text is logged, never parameter values.

  Attributes:
    name (str): Connection name from the configuration.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  def __init__(self, backend: DatabaseBackend, engine: Engine, slow_query: float) -> None:
    """Wrap a backend connection and register its health link.

    Args:
      backend: Backend connection to wrap.
      engine: Engine that receives the link health and provides the integration log.
      slow_query: Statements that take longer than this many seconds are logged as slow.
    """
    self.name = backend.name
    self._backend = backend
    self._engine = engine
    self._slow_query = slow_query
    self._link = f"database:{self.name}"
    engine.link.expect(self._link)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  async def execute(self, sql: str, params: Sequence[Any] | Mapping[str, Any] = (), *, timeout: float = 5) -> int:  # noqa: ASYNC109
    """Run a statement that returns no rows and commit it; see ``DatabaseBackend.execute``.

    Args:
      sql: Statement text with parameter placeholders.
      params: Values bound to the placeholders.
      timeout: Maximum duration of the statement, in seconds.

    Returns:
      int: Row count reported by the backend; DDL may report -1.

    Raises:
      DatabaseError: The statement failed.
      TimeoutError: The statement took longer than ``timeout``.
    """
    return await self._observe("execute", sql, self._backend.execute(sql, params, timeout=timeout))

  async def query(
    self, sql: str, params: Sequence[Any] | Mapping[str, Any] = (), *, timeout: float = 5, limit: int = 1000, max_bytes: int = 1_048_576  # noqa: ASYNC109
  ) -> list[dict[str, Any]]:
    """Run a query and return each row as a column-name dictionary; see ``DatabaseBackend.query``.

    Args:
      sql: Query text with parameter placeholders.
      params: Values bound to the placeholders.
      timeout: Maximum duration of the query, in seconds.
      limit: Maximum number of rows allowed.
      max_bytes: Maximum size of the text and binary values of all rows together.

    Returns:
      list[dict[str, Any]]: The result rows.

    Raises:
      DatabaseError: The query failed, or returned more than ``limit`` rows or ``max_bytes`` of data.
      TimeoutError: The query took longer than ``timeout``.
    """
    return await self._observe("query", sql, self._backend.query(sql, params, timeout=timeout, limit=limit, max_bytes=max_bytes))

  async def close(self) -> None:
    """Close the connection and remove its health link."""
    await self._backend.close()
    self._engine.link.remove(self._link)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Observation
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  async def _observe(self, operation: str, sql: str, call: Awaitable[Any]) -> Any:
    """Await one statement, then log it when it failed or was slow and report the link health."""
    logger = self._engine.integration_logger("database")
    started = now_monotonic()
    try:
      result = await call
    except (DatabaseError, TimeoutError) as error:
      reason = str(error) or "timed out"
      logger.warning("Database %s %s failed after %.2fs: %s | %s", self.name, operation, now_monotonic() - started, reason, shorten(sql))
      self._engine.link.fail(self._link, reason[:300])
      raise
    except Exception as error:  # pylint: disable=broad-exception-caught
      logger.exception("Database %s %s failed unexpectedly after %.2fs | %s",       self.name, operation, now_monotonic() - started, shorten(sql))
      self._engine.link.fail(self._link, f"{type(error).__name__}: {error}"[:300])
      raise
    elapsed = now_monotonic() - started
    if elapsed > self._slow_query:
      logger.warning("Database %s %s took %.2fs: %s", self.name, operation, elapsed, shorten(sql))
    self._engine.link.ok(self._link)
    return result


# =============================================================================
# DATABASE MANAGER
# =============================================================================
class DatabaseManager:
  """Hold the started database connections by name.

  Attributes:
    connections (dict[str, Database]): Open connections keyed by the name used in the configuration.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization and stopping
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  def __init__(self, connections: dict[str, Database]) -> None:
    """Create a manager for already opened connections.

    Args:
      connections: Open
    """
    self.connections = connections

  async def stop(self) -> None:
    """Close every connection."""
    for name, connection in self.connections.items():
      await connection.close()
      _LOGGER.info("Database connection %s closed", name)
    self.connections.clear()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  @classmethod
  def register_backend(cls, engine: Engine, backend: str, factory: BackendFactory) -> None:
    """Make a backend available to ``integrations.database`` connections.

    Args:
      engine: Engine that holds the backend registry.
      backend: Name used as ``backend`` in a connection, for example ``sqlite``.
      factory: Called as ``factory(name, options, project_root)`` to open one connection.
    """
    engine.integrations.setdefault(BACKENDS_KEY, {})[backend] = factory

  @classmethod
  def get_database(cls, app: Any, name: str) -> Database:
    """Return a started connection for an application.

    Args:
      app: Application whose engine holds the started database integration.
      name: Connection name from ``integrations.database.connections``.

    Returns:
      Database: The started connection.

    Raises:
      RuntimeError: The database integration did not start.
      KeyError: No connection with this name is configured.
    """
    manager = app.ctx.engine.integrations.get("database")
    if manager is None:
      raise RuntimeError("database integration is not started")
    try:
      return manager.connections[name]
    except KeyError:
      raise KeyError(f"database connection {name!r} is not configured") from None


# =============================================================================
# STARTUP
# =============================================================================
def start_from_config(engine: Engine, store: ProjectStore) -> None:
  """Open the connections under ``integrations.database.connections``.

  Args:
    engine: Engine that receives the started connections.
    store: Project configuration with the optional ``connections`` mapping.

  Raises:
    ValueError: A connection is not a mapping, names a backend that is not registered, or has a non-positive ``slow_query``.
  """
  config = store.config.get("integrations", {}).get("database") or {}
  connections = config.get("connections") or {}
  backends = engine.integrations.get(BACKENDS_KEY, {})
  opened: dict[str, Database] = {}
  for name, options in connections.items():
    if not isinstance(options, Mapping):
      raise ValueError(f"database connection {name} must be a mapping")
    backend = options.get("backend")
    factory = backends.get(backend)
    if factory is None:
      raise ValueError(
        f"database connection {name} uses backend {backend!r}, which is not registered; "
        "list the backend integration (for example database_sqlite) before database in integrations.core"
      )
    slow_query = float(options.get("slow_query", DEFAULT_SLOW_QUERY))
    if slow_query <= 0:
      raise ValueError(f"database connection {name} slow_query must be positive")
    opened[name] = Database(factory(name, options, store.project_root), engine, slow_query)
  engine.integrations["database"] = DatabaseManager(opened)
