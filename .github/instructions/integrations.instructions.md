---
applyTo: "base/integrations/**,base/core/**"
---

# Integrations and core lifecycle

## Ownership

- `core` owns lifecycle, the event bus, timers, health, supervision, and the project store.
- Each integration owns its own connection details and startup. Core code stays free of integration specifics.
- App lifecycle stays initialize, terminate, start, stop, reload.

## Concurrency

- One `asyncio` event loop; synchronous callbacks and blocking libraries use the bounded shared executor or `asyncio.to_thread()`.
- Never create a thread per application and never block the event loop.
- Shutdown guards test the engine's stopping flag, not whether it is running, because tests drive engines that were never started.
- Track shutdown-sensitive background tasks so engine stop cancels and awaits them.
- A callback handed to a library loop (for example the MQTT receive loop) must never raise; the library may end the connection.

## I/O rules

- Every network operation has an explicit timeout and is cancellable. A timeout must not leave a lock, socket, timer, or worker held.
- Reconnects use the shared backoff: `retry`, `retry_max`, and `retry_stable` from the integration config.
- Release queue counters and locks in `finally` blocks. Drops are logged as warnings.
- Do not weaken TLS or authentication. Validate external input and bound payload sizes.

## Home Assistant state

- `set_state` keeps the cached attributes of the entity and merges new ones on top. `replace=True` overwrites. Without the merge, Home Assistant loses the unit and draws a bar timeline instead of a graph.

## Startup

- An integration that needs startup registers a start function with the engine's startup registry. One without it is load-only.
- Keep startup details in the integration, not in bootstrap code.

## Reload

- A failed reload keeps the previous file `mtime` so the watcher retries.
