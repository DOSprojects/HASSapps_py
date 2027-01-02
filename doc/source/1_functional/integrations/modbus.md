# Modbus

## Purpose

`modbus` provides an asynchronous Modbus TCP `Connection` over `pymodbus`. It supports validated register reads, holding-register writes and coil writes. One connection lock serializes requests, so concurrent app callbacks wait for their own response without overlapping operations.

## Configuration and startup

List `modbus` in `integrations.core`. It has no `integrations.modbus` section and no automatic connection startup. Apps create a connection from their own `AppConfig.settings` and keep it in per-app state.

```python
cfg = self.ctx.config.settings["modbus"]
self.ctx.state["modbus"] = Connection(
  cfg["host"], cfg["port"], device_id=cfg["device_id"],
  timeout=cfg["timeout"], retries=cfg["retries"],
  retry_delay=cfg["retry_delay"], retry=cfg["retry"],
  retry_max=cfg["retry_max"], retry_stable=cfg["retry_stable"],
)
```

The constructor keys are `host`, `port`, `device_id`, `timeout`, `retries`, `retry`, `retry_max`, `retry_stable`, `retry_delay`, `fail_after`, `reconnect_each_request` and `request_gap`. Host and port, unit ID (0..255), positive timeout, retry counts and backoff values are validated. `close()` is called by apps in `terminate`.

## API and steps

`read_registers(function, first, last)` accepts function 3 or 4 and returns a list of register words. It permits 1..125 registers and addresses from 0 through 65535. `write_registers(address, value_or_values)` accepts one word or 1..123 words; `write_coil(address, bool)` writes one coil. `status()` returns `Status(status, n_retries, n_reconnect)`, and `counters()` returns the retry and reconnect totals.

The integration steps turn these calls into pipeline state and health events. `read_buffer` places registers into `state.buffer` as big-endian bytes and resets `buffer_pos`; `write_data` handles function 6 integer values or function 16 lists; `write_bool` requires a boolean.

```python
state = steps_base.PipelineState.init_pipeline(self, trigger="grid")
async with steps_base.asection(state, log=True):
  await modbus_steps.read_buffer(conn=self.conn, fc=4,
                                 first=33251, last=33274, state=state)
steps_buffer.read_uint16_scale(state, scale=0.1, digits=1)
```

Use the integration steps inside the async callback or an `asection`; subsequent [steps](../modules/steps.md) decode and publish the buffer.

## Async, blocking and cancellation handling

All Modbus operations are coroutines and use the async `pymodbus` client. Apps such as Solis and Enovates await them from async timer callbacks, so the event loop is not blocked by a synchronous socket call. The connection does not create an app thread or use a blocking fallback.

The connection lock is held for the complete request, including connection, retries and backoff waits. Waiting for the lock has a bounded timeout based on request timeout, retry delay and attempt count. Cancellation drops the active client, releases the lock in `finally`, and propagates `CancelledError`. `reconnect_each_request` closes the socket after successful requests; `request_gap` enforces a pause between requests.

## Timeouts, retries and reconnect backoff

Each attempt is bounded by the configured `timeout` (the wrapper bounds connect/request work at twice that value). `retries` adds attempts after transport, socket or timeout failures; `retry_delay` pauses between attempts. Device errors and invalid response lengths become `ModbusError` and are handled as failures.

After failed attempts, `fail_after` controls when reconnect backoff starts. The next request is blocked until `retry_at`; the delay doubles up to `retry_max` and resets after a stable connection lasting `retry_stable`. A successful recovery logs that the host is reachable again. Repeated failures are counted as failures but not logged repeatedly by the step layer: the first failure is logged as an error, later failures only at DEBUG until recovery.

## Validation, health and logging

Invalid ranges, function codes, register words, coil addresses and response lengths fail before or immediately after I/O. Each step reports `modbus:<host>:<port>` health events for retries, reconnects, success and failure. The first unavailable connection is warning-logged by the integration logger; later failures are suppressed until recovery. The connection counters expose retry and reconnect totals. No payload-size setting exists beyond Modbus protocol limits (125 read and 123 write registers).

## Testing

`tests/integrations/test_modbus_async.py` runs a local `pymodbus` simulator. It verifies function 3/4 reads, register and coil writes, invalid requests, device errors, serialized concurrent callers, cancellation lock release, retry/backoff recovery, reconnect-per-request, request gaps and repeated-failure stop types. `project/apps/a_modbus/solis.py` and `enovates.py` show production usage with timer polling, async sections and command writes.
