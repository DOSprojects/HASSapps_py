"""SQLite: the SQLite backend for the database integration.

The backend registers as ``sqlite`` for ``integrations.database``. Statements run in worker threads through ``asyncio.to_thread``, one at a time
per connection, so the event loop never blocks on the file.

Public API:

  - ``SqliteBackend``: one SQLite file connection, shared by all callers of the connection.

    - ``create(name, options, project_root)``: open the SQLite file of one connection
    - ``execute(sql, params=(), *, timeout=5)``: run a statement that returns no rows and commit it
    - ``query(sql, params=(), *, timeout=5, limit=1000, max_bytes=1048576)``: run a query and return each row as a column-name dictionary
    - ``close()``: interrupt a running statement and close the file
  - ``start_from_config(engine, store)``: register the ``sqlite`` backend for ``integrations.database``.

Settings:

  - ``path``: the database file, required. A relative path resolves from the project root and its folder is created.
  - ``busy_timeout``: seconds to wait for a locked file (default 5).
  - ``pragmas``: settings applied after opening, each as ``name=value``, for example ``journal_mode=WAL``.

Behavior:

  - Statements of one connection run one at a time in worker threads.
  - Closing twice is harmless.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import re
import sqlite3
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

# OWN MODULES
from core import Engine, ProjectStore

from integrations.database import DatabaseBackend, DatabaseError, DatabaseManager

# =============================================================================
# GLOBALS
# =============================================================================
_PRAGMA = re.compile(r"[a-z_]+\s*=\s*[\w.-]+", re.IGNORECASE)


# =============================================================================
# CONNECTION IMPLEMENTATION
# =============================================================================
class SqliteBackend(DatabaseBackend):
  """One SQLite file connection, shared by all callers of the connection.

  A timed-out or cancelled statement is interrupted, and the connection stays busy until its worker thread has stopped, so later statements never overlap
  with it. Statements wait in the event loop, not in worker threads.

  Attributes:
    name (str): Connection name from the configuration.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization and creation
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  def __init__(self, name: str, path: Path, busy_timeout: float, pragmas: Sequence[str] = ()) -> None:
    """Open the SQLite file.

    Args:
      name: Connection name from the configuration.
      path: SQLite file to open.
      busy_timeout: Seconds to wait on a locked file.
      pragmas: Settings applied after opening, each as ``name=value``, for example ``journal_mode=WAL``.
    """
    self.name = name
    self._queue = asyncio.Lock()
    self._closed = False
    self._lock = threading.Lock()
    self._connection = sqlite3.connect(path, timeout=busy_timeout, check_same_thread=False)
    for pragma in pragmas:
      self._connection.execute(f"PRAGMA {pragma}")

  @classmethod
  def create(cls, name: str, options: Mapping[str, Any], project_root: Path) -> SqliteBackend:
    """Open the SQLite file of one connection.

    Args:
      name: Connection name, used in error messages.
      options: Connection settings: ``path`` (required; relative paths resolve from the project root and their folder is created, for example ``db_sqlite/hassapps.db``), optional ``busy_timeout`` in
        seconds, and optional ``pragmas``, a list of ``name=value`` strings such as ``journal_mode=WAL`` or ``foreign_keys=ON``.
      project_root: Project root for relative paths.

    Returns:
      SqliteBackend: The open connection.

    Raises:
      ValueError: ``path`` is missing or a relative path escapes the project root, ``busy_timeout`` is not positive, or a pragma is not a ``name=value`` string.
      DatabaseError: The file cannot be opened or a pragma is rejected.
    """
    path = options.get("path")
    if not path:
      raise ValueError(f"database connection {name} needs a path")
    busy_timeout = float(options.get("busy_timeout", 5))
    if busy_timeout <= 0:
      raise ValueError(f"database connection {name} busy_timeout must be positive")
    pragmas = options.get("pragmas") or []
    if not isinstance(pragmas, list) or not all(isinstance(pragma, str) and _PRAGMA.fullmatch(pragma) for pragma in pragmas):
      raise ValueError(f"database connection {name} pragmas must be a list of name=value strings, for example journal_mode=WAL")
    file = Path(path)
    if not file.is_absolute():
      file = (project_root / file).resolve()
      if not file.is_relative_to(project_root.resolve()):
        raise ValueError(f"database connection {name} path {path} escapes the project root")
      file.parent.mkdir(parents=True, exist_ok=True)
    try:
      return cls(name, file, busy_timeout, pragmas)
    except sqlite3.Error as error:
      raise DatabaseError(f"database connection {name} cannot open {file}: {error}") from error

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  async def execute(self, sql: str, params: Sequence[Any] | Mapping[str, Any] = (), *, timeout: float = 5) -> int:  # noqa: ASYNC109
    """Run a statement that returns no rows, such as INSERT, UPDATE, DELETE, or DDL, and commit it.

    Args:
      sql: Statement text with parameter placeholders.
      params: Values bound to the placeholders.
      timeout: Maximum duration of the statement, in seconds.

    Returns:
      int: Row count reported by SQLite; DDL reports -1.

    Raises:
      DatabaseError: The statement failed.
      TimeoutError: The statement did not finish in time and was interrupted.
    """
    return await self._run(timeout, self._execute, sql, params)

  async def query(
    self, sql: str, params: Sequence[Any] | Mapping[str, Any] = (), *, timeout: float = 5, limit: int = 1000, max_bytes: int = 1_048_576  # noqa: ASYNC109
  ) -> list[dict[str, Any]]:
    """Run a query and return each row as a column-name dictionary.

    The statement is committed afterwards, so a write that returns rows, such as ``INSERT ... RETURNING``, is persisted.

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
      TimeoutError: The query did not finish in time and was interrupted.
    """
    return await self._run(timeout, self._query, sql, params, limit, max_bytes)

  async def close(self) -> None:
    """Interrupt a running statement and close the file; closing twice is harmless."""
    if self._closed:
      return
    self._closed = True
    self._connection.interrupt()
    await asyncio.to_thread(self._close)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Statement running
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  async def _run(self, timeout: float, function: Callable[..., Any], *args: Any) -> Any:  # noqa: ASYNC109
    """Run one blocking function in a worker thread, one statement at a time.

    On timeout or cancellation the statement is interrupted and awaited, so the connection is free again when this raises.

    Args:
      timeout: Seconds to wait for the function.
      function: Blocking function to run.
      *args: Arguments passed to the function.

    Returns:
      Any: The result of the function.

    Raises:
      TimeoutError: The function did not finish in time.
    """
    async with self._queue:
      task = asyncio.ensure_future(asyncio.to_thread(function, *args))
      try:
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done:
          raise TimeoutError
        return task.result()
      except (TimeoutError, asyncio.CancelledError):
        self._connection.interrupt()
        await asyncio.gather(task, return_exceptions=True)
        raise

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Blocking operations, run in worker threads
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  def _execute(self, sql: str, params: Sequence[Any] | Mapping[str, Any]) -> int:
    """Run and commit one statement while holding the connection lock."""
    with self._lock:
      try:
        cursor = self._connection.execute(sql, params)
        self._connection.commit()
        return cursor.rowcount
      except sqlite3.Error as error:
        self._connection.rollback()
        raise DatabaseError(f"{self.name}: {error}") from error

  def _query(self, sql: str, params: Sequence[Any] | Mapping[str, Any], limit: int, max_bytes: int) -> list[dict[str, Any]]:
    """Run one query while holding the connection lock and fail when more than ``limit`` rows or ``max_bytes`` of data come back."""
    with self._lock:
      try:
        cursor = self._connection.execute(sql, params)
        columns = [column[0] for column in cursor.description or ()]
        found: list[tuple[Any, ...]] = []
        size = 0
        for row in cursor:
          if len(found) == limit:
            raise DatabaseError(f"{self.name}: query returned more than {limit} rows")
          size += sum(len(value) for value in row if isinstance(value, str | bytes))
          if size > max_bytes:
            raise DatabaseError(f"{self.name}: query returned more than {max_bytes} bytes")
          found.append(row)
        self._connection.commit()
      except DatabaseError:
        self._connection.rollback()
        raise
      except sqlite3.Error as error:
        self._connection.rollback()
        raise DatabaseError(f"{self.name}: {error}") from error
    return [dict(zip(columns, row, strict=True)) for row in found]

  def _close(self) -> None:
    """Close the file once the connection lock is free."""
    with self._lock:
      self._connection.close()


# =============================================================================
# STARTUP
# =============================================================================
def start_from_config(engine: Engine, store: ProjectStore) -> None:
  """Register the ``sqlite`` backend for ``integrations.database``.

  Args:
    engine: Engine that holds the backend registry.
    store: Project configuration; not used, connections open when ``integrations.database`` starts.
  """
  DatabaseManager.register_backend(engine, "sqlite", SqliteBackend.create)
