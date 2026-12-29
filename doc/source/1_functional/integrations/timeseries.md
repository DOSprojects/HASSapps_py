# Timeseries integration

The `timeseries` integration provides named connections for non-blocking point writes and asynchronous queries. Applications enqueue points locally; a background task batches them and sends them through a registered backend. The InfluxDB implementation is provided by `timeseries_influxdb`.

## Startup and configuration

Load the backend before the integration:

```yaml
integrations:
  core:
    - timeseries_influxdb
    - timeseries
```

The integration reads `integrations.timeseries.connections`. Each connection requires `backend` and accepts these queue settings:

| Key | Default | Meaning |
|---|---:|---|
| `batch_size` | 500 | Maximum points in one write request. |
| `flush_interval` | 1.0 | Seconds to wait for a partial batch. |
| `queue_size` | 10000 | Maximum queued points. |

All three settings must be positive. The backend-specific settings are passed unchanged to its factory. `TimeseriesManager.get_timeseries(app, name)` returns a configured connection; a missing integration raises `RuntimeError` and an unknown name raises `KeyError`.

## Application API

`Point(measurement, fields, tags={}, time_ns=...)` represents one sample. Measurement and field/tag names must be non-empty, at least one field is required, and float fields must be finite. `Timeseries.write(point)` is non-blocking and returns `True` when queued or `False` when the queue is full. `Timeseries.query(query, limit=...)` is a coroutine and returns row dictionaries with string values.

Pipeline steps provide the common app shape:

```python
from integrations.timeseries import TimeseriesManager
from integrations.timeseries.steps import write_data, read_data
from modules.steps.steps_base import PipelineState

connection = TimeseriesManager.get_timeseries(self, "main")
write_data(timeseries=connection, measurement="temperature",
           tags={"room": "kitchen"},
           state=PipelineState.from_data({"value": 21.5}))
state = PipelineState.from_data(None)
await read_data(timeseries=connection,
                query='from(bucket: "hass")', state=state, limit=100)
```

The write step requires mapping data and leaves it unchanged. Invalid points become `PipelineStop`. The read step replaces data with query rows and turns backend errors or timeouts into `PipelineStop`.

## InfluxDB backend

`timeseries_influxdb` registers the `influxdb` backend. A connection requires `url`, `token`, `org` and `bucket`; `url` must use `http://` or `https://`, and `timeout` is an optional positive request timeout (default 5 seconds). Writes use `/api/v2/write` with nanosecond precision and line protocol. Queries send Flux to `/api/v2/query` and parse annotated CSV across tables. CSV values remain strings and the row limit is enforced while parsing.

The token is sent in the authorization header and is not included in error descriptions or logs.

## Batching, cancellation and shutdown

The first write starts one background flush task. It sends a batch when `batch_size` is reached or `flush_interval` expires. A full queue drops the new point, increments `dropped`, and logs a warning. A failed batch is logged as an error and its points are dropped; the writer continues with later batches. `stop()` cancels the writer, drains and sends remaining queued points in batches, then closes the backend. Queries do not wait for queued writes.

HTTP requests use the configured `httpx` timeout. HTTP and response errors become `TimeseriesError`. The integration does not retry failed batches. Shutdown flushing awaits each remaining batch.

## Failure handling and logging

Invalid point data is rejected before enqueueing. Backend write failures log the connection name and number of dropped points. Queue drops log the measurement and cumulative drop count. Query and write errors are surfaced to callers as `TimeseriesError`, or as `PipelineStop` through the steps.

Each configured connection registers the health link `timeseries:<name>` at startup. A sent batch or a query marks it `ok`; a failed batch or query marks it `fail`.

## Testing

Tests use a fake backend to verify batching, partial flushes at shutdown, queue drops, failed-batch recovery, and close behaviour. InfluxDB tests use `httpx.MockTransport` to verify line escaping, request paths and parameters, CSV parsing, HTTP error conversion, and that authorization is sent without being logged. No InfluxDB server is required.

See also [Database](database.md) and [Serial](serial.md).
