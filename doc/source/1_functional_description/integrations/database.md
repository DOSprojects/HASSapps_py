# Database integration

The `database` integration opens named asynchronous database connections and exposes a backend-independent API to applications. It validates configuration at startup, serializes access within each backend connection, and reports connection health as `database:<name>` engine links.

## Startup and configuration

List a backend before `database` in `integrations.core`. For SQLite, the order is:

```yaml
integrations:
  core:
    - database_sqlite
    - database
```

The integration reads `integrations.database.connections`. Each connection is a mapping with:

| Key | Meaning |
|---|---|
| `backend` | Registered backend name, currently `sqlite` when `database_sqlite` is loaded. |
| `slow_query` | Optional positive seconds; statements taking longer are logged (default `1.0`). |

A connection must name a registered backend. Invalid connection mappings and non-positive `slow_query` values stop startup. The manager stores connections by name; applications retrieve one with `DatabaseManager.get_database(app, name)`. A missing integration raises `RuntimeError`; an unknown name raises `KeyError`.

## Application API

`Database.execute(sql, params=(), timeout=5)` runs and commits a statement and returns its row count. `Database.query(sql, params=(), timeout=5, limit=1000, max_bytes=1048576)` returns rows as dictionaries keyed by column name. Both methods are coroutines. Parameters are bound separately from SQL text and may be a sequence, mapping, or empty tuple.

The database steps adapt this API to a pipeline:

```python
from integrations.database import DatabaseManager
from integrations.database.steps import read_data, write_data
from modules.steps.steps_base import PipelineState

database = DatabaseManager.get_database(self, "main")
await write_data(database=database,
                 sql="INSERT INTO events (name, value) VALUES (?, ?)",
                 state=PipelineState.from_data(["meter", 1.5]))
state = PipelineState.from_data({"name": "meter"})
await read_data(database=database,
                sql="SELECT name, value FROM events WHERE name = :name",
                state=state)
# state.data is a list of row dictionaries
```

`write_data` leaves pipeline data unchanged. `read_data` replaces it with rows. Pipeline data must be `None`, a list/tuple, or a mapping; other values become a `PipelineStop`. Step failures, backend failures, row-limit violations, byte-limit violations, and timeouts become `PipelineStop` using the selected `stop_type`.

## SQLite backend

`database_sqlite` registers the `sqlite` backend; it does not open connections by itself. A SQLite connection accepts:

```yaml
integrations:
  database:
    connections:
      main:
        backend: sqlite
        path: db_sqlite/hassapps.db
        busy_timeout: 5
        pragmas: [journal_mode=WAL, foreign_keys=ON]
        slow_query: 1.0
```

`path` is required. Relative paths resolve inside the project root and their parent directory is created; paths escaping the root are rejected. Absolute paths are allowed. `busy_timeout` must be positive. `pragmas` is an optional list of validated `name=value` strings.

SQLite statements run through `asyncio.to_thread`, never directly on the event loop, and one statement runs at a time per connection. Queries commit too, so a statement such as `INSERT ... RETURNING` remains persisted. Results are bounded by `limit` and `max_bytes`.

## Timeouts, cancellation and shutdown

Each operation has an explicit timeout. SQLite interrupts a timed-out or cancelled statement and waits for its worker to finish before releasing the connection, so a later statement can safely run. Closing a connection interrupts an active statement and closes the file. The database manager closes all connections during engine shutdown and removes their health links.

## Failure handling and logging

`DatabaseError` represents backend failures and rejected result bounds. Failed and timed-out operations are logged to the `database` integration logger with the connection name, operation, duration and shortened SQL text; parameter values are not logged. Slow successful statements are warnings when they exceed `slow_query`. Successful operations mark the connection health link `ok`; failures mark it `fail` until a later success.

## Testing

Tests use temporary SQLite files and a small fake engine that records health-link events. They cover parameter binding, path and pragma validation, row and byte limits, locked files, slow statements, cancellation, close interruption, logging without parameter values, and pipeline failures. The example database app is tested with the same temporary backend and a synthetic Home Assistant state-change payload. No live database service is required.

See also [Timeseries](timeseries.md) for queued measurements and [Serial](serial.md) for asynchronous device I/O.
