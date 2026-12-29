"""Database integration tests.

Verify the SQLite backend round trip with parameterized values, backend and connection validation, and pipeline steps that stop on bad
parameters, failed statements, row limits and timeouts.
"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

from core import ProjectStore
from integrations.database import Database, DatabaseError, DatabaseManager, read_data, write_data
from integrations.database import start_from_config as start_database
from integrations.database_sqlite import start_from_config as start_sqlite
from modules.steps.steps_base import PipelineState, PipelineStop


class SlowDatabase:
  """Fake connection whose statements never finish within the step timeout."""

  name = "slow"

  async def execute(self, sql, params=(), *, timeout=5):  # noqa: ASYNC109
    await asyncio.sleep(10)
    return 0

  async def query(self, sql, params=(), *, timeout=5, limit=1000, max_bytes=1_048_576):  # noqa: ASYNC109
    await asyncio.sleep(10)
    return []

  async def close(self):
    return None


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
  """Verify SQLite round trips, configuration errors and pipeline step failures."""

  def setUp(self):
    self._temp = tempfile.TemporaryDirectory()
    self.root = Path(self._temp.name)
    (self.root / "data").mkdir()
    self.engine = MagicMock(integrations={})
    self.store = cast(ProjectStore, SimpleNamespace(config={"integrations": {"database": {"connections": {
      "main": {"backend": "sqlite", "path": "data/test.db", "busy_timeout": 1},
    }}}}, project_root=self.root))
    start_sqlite(self.engine, self.store)
    start_database(self.engine, self.store)
    self.manager: DatabaseManager = self.engine.integrations["database"]
    self.app = SimpleNamespace(ctx=SimpleNamespace(engine=self.engine))
    self.db = DatabaseManager.get_database(self.app, "main")

  async def asyncTearDown(self):
    await self.manager.stop()
    self._temp.cleanup()

  async def test_round_trip_keeps_parameter_values_out_of_the_sql_text(self):
    create = PipelineState.from_data(None)
    await write_data(database=self.db, sql="CREATE TABLE events (name TEXT, value REAL)", state=create)
    quoted = "O'Brien; DROP TABLE events"
    write = PipelineState.from_data([quoted, 1.5])
    await write_data(database=self.db, sql="INSERT INTO events (name, value) VALUES (?, ?)", state=write)
    read = PipelineState.from_data({"name": quoted})
    await read_data(database=self.db, sql="SELECT name, value FROM events WHERE name = :name", state=read)
    self.assertEqual(read.data, [{"name": quoted, "value": 1.5}])
    self.assertTrue((self.root / "data" / "test.db").is_file())

  async def test_unknown_backend_names_the_connection(self):
    store = cast(ProjectStore, SimpleNamespace(config={"integrations": {"database": {"connections": {"bad": {"backend": "postgres"}}}}}, project_root=self.root))
    with self.assertRaisesRegex(ValueError, "database connection bad uses backend 'postgres'"):
      start_database(MagicMock(integrations={}), store)

  async def test_missing_connection_is_reported(self):
    with self.assertRaisesRegex(KeyError, "'missing' is not configured"):
      DatabaseManager.get_database(self.app, "missing")

  async def test_invalid_parameters_stop_the_pipeline(self):
    state = PipelineState.from_data(42)
    with self.assertRaisesRegex(PipelineStop, "need a list, tuple, dict or None"):
      await write_data(database=self.db, sql="SELECT 1", state=state)

  async def test_bad_sql_stops_the_pipeline(self):
    state = PipelineState.from_data(None)
    with self.assertRaisesRegex(PipelineStop, "database read on main failed"):
      await read_data(database=self.db, sql="SELECT * FROM no_such_table", state=state)

  async def test_row_limit_stops_the_pipeline(self):
    await self.db.execute("CREATE TABLE numbers (value INTEGER)")
    await self.db.execute("INSERT INTO numbers (value) VALUES (1), (2), (3)")
    with self.assertRaisesRegex(DatabaseError, "more than 2 rows"):
      await self.db.query("SELECT value FROM numbers", limit=2)

  async def test_slow_statement_times_out_as_pipeline_stop(self):
    state = PipelineState.from_data(None)
    with self.assertRaisesRegex(PipelineStop, "timed out"):
      await read_data(database=cast(Database, SlowDatabase()), sql="SELECT 1", state=state, timeout=0.05)


if __name__ == "__main__":
  unittest.main()
