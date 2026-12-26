# Serial integration

The `serial` integration provides named asynchronous serial connections for byte and line protocols. Connections are configured at startup but open lazily on the first read or write, so an unavailable device does not prevent the runtime from starting.

## Startup and configuration

The integration reads `integrations.serial.connections`:

```yaml
integrations:
  core:
    - serial
  serial:
    connections:
      meter:
        port: COM3
        baudrate: 9600
        bytesize: 8
        parity: N
        stopbits: 1
        open_timeout: 5
```

`port` is required. `baudrate` and `open_timeout` must be positive. Defaults are 9600, 8 data bits, `N` parity, 1 stop bit and a five-second open timeout. `bytesize` must be 5, 6, 7 or 8; `parity` is `N`, `E`, `O`, `M` or `S` (case-insensitive); `stopbits` is 1, 1.5 or 2. Invalid mappings stop integration startup. `SerialManager.get_serial(app, name)` returns a configured connection.

## Application API

`SerialConnection.write(data, timeout=...)` sends bytes and waits for `drain()`. `SerialConnection.read_line(timeout=...)` returns bytes through and including the next `\\n`. Both methods serialize operations with one connection lock. `close()` closes an open port.

Pipeline steps make serial protocols fit a pipeline:

```python
from integrations.serial import SerialManager
from integrations.serial.steps import read_line, write_bytes
from modules.steps.steps_base import PipelineState

connection = SerialManager.get_serial(self, "meter")
await write_bytes(connection=connection,
                  state=PipelineState.from_data("READ\\n"), timeout=2)
state = PipelineState.from_data(None)
await read_line(connection=connection, state=state, timeout=2)
# state.data is decoded text without CR/LF
```

`write_bytes` accepts `bytes` or UTF-8 `str` and leaves pipeline data unchanged. `read_line` strips `\\r` and `\\n`, decodes UTF-8 with replacement for invalid bytes, and stores the result in `state.data`. Step failures become `PipelineStop` using the requested `stop_type`.

## Timeouts, reconnect and cancellation

Opening waits for the smaller of the operation timeout and `open_timeout`. Reading and writing use the caller timeout. An open, read or write failure—including an `OSError`, timeout, incomplete line or line-length overflow—closes and forgets the port before raising `SerialError`. The next operation opens it again. The connection lock is released by the async context manager even when cancellation or failure occurs.

The integration has no retry loop or reconnect task; recovery is lazy on the next operation. Engine shutdown closes every configured connection, including only those that were opened.

## Failure handling and logging

`SerialError` identifies open, read and write failures. Successful opens are logged at info level with the connection name and port. Close failures are warnings and do not replace the original operation result. Pipeline steps preserve the serial error text in their `PipelineStop`.

Each configured connection registers the health link `serial:<name>` at startup. A successful write or read marks it `ok`, a failed one marks it `fail`.

## Testing

Tests replace `serial_asyncio.open_serial_connection` with async fakes. They verify line framing, writes, lazy opening, reopening after a failed drain, framing validation, missing ports, and conversion of port errors to pipeline stops. No serial hardware is required.

See also [Database](database.md) and [Timeseries](timeseries.md).
