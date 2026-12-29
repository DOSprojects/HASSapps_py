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

## Entity backends

- Entity states are read and written through `Entities` (`core/entities.py`). A backend is an integration with `entity_domains`: a tuple such as `("mem",)`, or `"*"` for the default backend (`hass`). Backends are looked up on every call; no code in core names a backend.
- A backend that caches records extends `EntityStore` (`core/entity_store.py`) and publishes `state_changed` with `state_changed_data`.
- `set_state` keeps the cached attributes of the entity and merges new ones on top. `replace=True` overwrites. Without the merge, Home Assistant loses the unit and draws a bar timeline instead of a graph.

## Health

- A connection reports `engine.link.ok(name)` and `engine.link.fail(name, message)` on each operation, and `engine.link.expect(name)` at start (inside an app: `ctx.link.*`), so it appears in the health report before its first call. Name links `<integration>:<target>`, for example `serial:<name>`.

## Docstrings and helpers

- A module docstring in core and integrations follows the structure in `copilot-instructions.md` (Public API, Settings, Events, Behavior where they apply) and is valid reStructuredText.
- Shared parsers, validators and math go in `core/utils.py`, time helpers in `core/utils_time.py`; do not copy them into an integration.

## Startup

- An integration with a `start_from_config(engine, store)` function is started with its `integrations.<name>` section. One without it is load-only, a library that apps import.
- Keep startup details in the integration, not in bootstrap code.

## Reload

- A failed reload keeps the previous file `mtime` so the watcher retries.
